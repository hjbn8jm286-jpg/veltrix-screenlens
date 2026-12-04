import AppKit
import PDFKit
import Vision
import CoreText

struct NoteError: LocalizedError { let text: String; var errorDescription: String? { text } }
enum NoteCodec {
    static let imports = ["xlsx","pptx","md","markdown","html","htm","odt","csv","json","jsonl","doc","docx","pdf","tsv","txt","pages","numbers","rtf","png","jpg","jpeg","heic","tiff"]
    static let exports = ["docx","pdf","xlsx","csv","tsv","txt","rtf","doc","json","jsonl","html","md"]
    static func ocr(_ image: CGImage) throws -> String {
        let request = VNRecognizeTextRequest(); request.recognitionLevel = .accurate; let language=UserDefaults.standard.string(forKey:"classroom.ocrLanguage") ?? "中英混合";request.recognitionLanguages = language=="中文" ? ["zh-Hans"] : language=="英文" ? ["en-US"] : ["zh-Hans","en-US"]
        try VNImageRequestHandler(cgImage:image).perform([request])
        return (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator:"\n")
    }
    static func read(_ url: URL) throws -> String {
        try Task.checkCancellation()
        let access = url.startAccessingSecurityScopedResource(); defer { if access { url.stopAccessingSecurityScopedResource() } }
        let values = try url.resourceValues(forKeys:[.fileSizeKey,.isDirectoryKey])
        guard (values.fileSize ?? 0) <= 64_000_000 else { throw NoteError(text:"文件超过64MB，请拆分导入") }
        let ext = url.pathExtension.lowercased()
        guard imports.contains(ext) else { throw NoteError(text:"不支持的文件格式："+ext) }
        if ["xlsx","pptx","html","htm","odt"].contains(ext){return try StructuredNoteImport.read(url)}
        if ["pages","numbers"].contains(ext) { return try readIWork(url) }
        if ext == "pdf" {
            guard let pdf = PDFDocument(url:url), pdf.pageCount <= 100 else { throw NoteError(text:"PDF无法读取或超过100页") }
            var pages: [String] = []
            for i in 0..<pdf.pageCount {
                try Task.checkCancellation()
                guard let page = pdf.page(at:i) else { continue }
                if let text = page.string, !text.trimmingCharacters(in:.whitespacesAndNewlines).isEmpty { pages.append(text) }
                else {
                    let image = page.thumbnail(of:NSSize(width:2048,height:2048),for:.mediaBox)
                    if let cg = image.cgImage(forProposedRect:nil,context:nil,hints:nil) { pages.append(try ocr(cg)) }
                }
            }
            return pages.joined(separator:"\n\n")
        }
        if ["png","jpg","jpeg","heic","tiff"].contains(ext) {
            guard let image = NSImage(contentsOf:url), let cg = image.cgImage(forProposedRect:nil,context:nil,hints:nil), cg.width*cg.height <= 70_000_000 else { throw NoteError(text:"图片无法读取或过大") }
            return try ocr(cg)
        }
        if ["doc","docx","rtf"].contains(ext) { return try NSAttributedString(url:url,options:[:],documentAttributes:nil).string }
        let data = try Data(contentsOf:url)
        if ext == "json", let object = try? JSONSerialization.jsonObject(with:data), let dict = object as? [String:Any], let text = dict["text"] as? String { return text }
        if let text = String(data:data,encoding:.utf8) {
            if ext=="jsonl"{
                let rows=text.components(separatedBy:.newlines).filter{!$0.trimmingCharacters(in:.whitespaces).isEmpty}
                let values=rows.compactMap{line -> String? in guard let value=try? JSONSerialization.jsonObject(with:Data(line.utf8)) as? [String:Any] else{return nil};return value["text"] as? String}
                if values.count==rows.count{return values.joined(separator:"\n")}
            }
            return text
        }
        if let text = String(data:data,encoding:.utf16) { return text }
        throw NoteError(text:"文本不是 UTF-8 或 UTF-16 编码")
    }
    private static func readIWork(_ url: URL) throws -> String {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at:folder,withIntermediateDirectories:true); defer { try? FileManager.default.removeItem(at:folder) }
        let pages = url.pathExtension.lowercased() == "pages"
        let output = folder.appendingPathComponent(pages ? "export.txt" : "export.csv")
        let script = """
        on run argv
            set inputFile to POSIX file (item 1 of argv)
            set outputFile to POSIX file (item 2 of argv)
            tell application id "\(pages ? "com.apple.iWork.Pages" : "com.apple.iWork.Numbers")"
                set sourceDocument to missing value
                set openedByImporter to false
                repeat with candidateDocument in documents
                    try
                        if (file of candidateDocument as alias) is (inputFile as alias) then set sourceDocument to contents of candidateDocument
                    end try
                end repeat
                if sourceDocument is missing value then
                    set sourceDocument to open inputFile
                    set openedByImporter to true
                end if
                export sourceDocument to outputFile as \(pages ? "unformatted text" : "CSV")
                if openedByImporter then close sourceDocument saving no
            end tell
        end run
        """
        let process = Process(); process.executableURL = URL(fileURLWithPath:"/usr/bin/osascript"); process.arguments = ["-e",script,url.path,output.path]
        let errors = Pipe(); process.standardError = errors
        try process.run(); let error = errors.fileHandleForReading.readDataToEndOfFile(); process.waitUntilExit()
        guard process.terminationStatus == 0 else { throw NoteError(text:"需要已安装的 Pages/Numbers 及系统自动化授权："+(String(data:error,encoding:.utf8) ?? "转换失败")) }
        if let text = try? String(contentsOf:output,encoding:.utf8) { return text }
        let files = FileManager.default.enumerator(at:folder,includingPropertiesForKeys:nil)?.allObjects as? [URL] ?? []
        let sheets = try files.filter { $0.pathExtension == "csv" }.sorted { $0.path < $1.path }.map { try String(contentsOf:$0,encoding:.utf8) }
        guard !sheets.isEmpty else { throw NoteError(text:"Numbers没有导出可读表格") }; return sheets.joined(separator:"\n\n")
    }
    static func write(_ text: String, to url: URL) throws {
        let ext = url.pathExtension.lowercased()
        let string = NSAttributedString(string:text,attributes:[.font:NSFont.systemFont(ofSize:12),.foregroundColor:NSColor.black])
        if ext == "pdf" {
            let data = NSMutableData(); var box = CGRect(x:0,y:0,width:595,height:842)
            guard let consumer = CGDataConsumer(data:data), let context = CGContext(consumer:consumer,mediaBox:&box,nil) else { throw NoteError(text:"PDF初始化失败") }
            let setter = CTFramesetterCreateWithAttributedString(string); var offset = 0
            repeat {
                context.beginPDFPage(nil)
                let frame = CTFramesetterCreateFrame(setter,CFRange(location:offset,length:0),CGPath(rect:box.insetBy(dx:42,dy:42),transform:nil),nil)
                CTFrameDraw(frame,context); let visible = CTFrameGetVisibleStringRange(frame)
                context.endPDFPage()
                if string.length > 0 && visible.length == 0 { throw NoteError(text:"PDF分页失败") }
                offset += visible.length
            } while offset < string.length
            context.closePDF(); try (data as Data).write(to:url,options:.atomic); return
        }
        let types: [String:NSAttributedString.DocumentType] = ["docx":.officeOpenXML,"doc":.docFormat,"rtf":.rtf]
        if let type = types[ext] { try string.data(from:NSRange(location:0,length:string.length),documentAttributes:[.documentType:type]).write(to:url,options:.atomic); return }
        if ext == "xlsx" { try spreadsheet(text,to:url); return }
        let output: Data
        switch ext {
        case "json": output = try JSONSerialization.data(withJSONObject:["format":"ScreenLensNote/1","text":text],options:[.prettyPrinted,.sortedKeys])
        case "jsonl": output = try text.components(separatedBy:"\n").map { String(data:try JSONSerialization.data(withJSONObject:["text":$0]),encoding:.utf8)! }.joined(separator:"\n").data(using:.utf8)!
        case "csv": output = (text.components(separatedBy:"\n").map { line in line.components(separatedBy:"\t").map { "\""+$0.replacingOccurrences(of:"\"",with:"\"\"")+"\"" }.joined(separator:",") }.joined(separator:"\r\n")).data(using:.utf8)!
        case "tsv": output = Data(text.utf8)
        case "html": output = ("<!doctype html><meta charset=\"utf-8\"><pre>"+escape(text)+"</pre>").data(using:.utf8)!
        case "txt","md","markdown": output = Data(text.utf8)
        default: throw NoteError(text:"不支持此导出格式")
        }
        try output.write(to:url,options:.atomic)
    }
    static func escape(_ text:String)->String { text.replacingOccurrences(of:"&",with:"&amp;").replacingOccurrences(of:"<",with:"&lt;").replacingOccurrences(of:">",with:"&gt;").replacingOccurrences(of:"\"",with:"&quot;") }
    private static func spreadsheet(_ text:String,to url:URL)throws {
        guard text.unicodeScalars.allSatisfy({$0.value==9 || $0.value==10 || $0.value==13 || ($0.value>=32 && $0.value<=0xD7FF) || ($0.value>=0xE000 && $0.value<=0xFFFD) || ($0.value>=0x10000 && $0.value<=0x10FFFF)}) else{throw NoteError(text:"笔记包含XML不支持的控制字符，请改用TXT/JSON或清理后再导出表格")}
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at:dir) }
        let lines = text.components(separatedBy:"\n")
        guard lines.count <= 1_048_576 else { throw NoteError(text:"笔记超过 XLSX 行数或单元格文字限制，请导出 Word 或 TXT") }
        func columnName(_ index:Int)->String {var value=index+1;var name="";while value>0{value-=1;name=String(UnicodeScalar(65+value%26)!)+name;value/=26};return name}
        let rows = try lines.enumerated().map { i,line -> String in
            let values=line.components(separatedBy:"\t")
            guard values.count<=16384,values.allSatisfy({$0.utf16.count<=32767}) else{throw NoteError(text:"表格超过XLSX列数或单元格文字限制")}
            let cells=values.enumerated().map { column,value in "<c r=\"\(columnName(column))\(i+1)\" t=\"inlineStr\"><is><t xml:space=\"preserve\">\(escape(value))</t></is></c>" }.joined()
            return "<row r=\"\(i+1)\">\(cells)</row>"
        }.joined()
        // Plain notes become one editable spreadsheet column, one line per row.
        let files = ["[Content_Types].xml":"<Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\"><Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/><Default Extension=\"xml\" ContentType=\"application/xml\"/><Override PartName=\"/xl/workbook.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml\"/><Override PartName=\"/xl/worksheets/sheet1.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml\"/></Types>","_rels/.rels":"<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\"><Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument\" Target=\"xl/workbook.xml\"/></Relationships>","xl/workbook.xml":"<workbook xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\" xmlns:r=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships\"><sheets><sheet name=\"课堂笔记\" sheetId=\"1\" r:id=\"rId1\"/></sheets></workbook>","xl/_rels/workbook.xml.rels":"<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\"><Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet\" Target=\"worksheets/sheet1.xml\"/></Relationships>","xl/worksheets/sheet1.xml":"<worksheet xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\"><sheetData>\(rows)</sheetData></worksheet>"]
        for (path,content) in files { let file = dir.appendingPathComponent(path); try FileManager.default.createDirectory(at:file.deletingLastPathComponent(),withIntermediateDirectories:true); try Data(content.utf8).write(to:file) }
        let process = Process(); process.executableURL = URL(fileURLWithPath:"/usr/bin/zip"); let archive = dir.appendingPathComponent("note.xlsx"); process.currentDirectoryURL = dir; process.arguments = ["-qr",archive.path,"[Content_Types].xml","_rels","xl"]; try process.run(); process.waitUntilExit(); guard process.terminationStatus == 0 else { throw NoteError(text:"表格打包失败") }; try Data(contentsOf:archive).write(to:url,options:.atomic)
    }
}
