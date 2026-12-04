import Foundation
@main struct StructuredNoteCheck {
    static func zip(_ files:[String:String],to archive:URL)throws {
        let folder=FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at:folder,withIntermediateDirectories:true);defer{try? FileManager.default.removeItem(at:folder)}
        for (path,text) in files{let file=folder.appendingPathComponent(path);try FileManager.default.createDirectory(at:file.deletingLastPathComponent(),withIntermediateDirectories:true);try Data(text.utf8).write(to:file)}
        let process=Process();process.executableURL=URL(fileURLWithPath:"/usr/bin/zip");process.currentDirectoryURL=folder;process.arguments=["-qr",archive.path,"."];try process.run();process.waitUntilExit();precondition(process.terminationStatus==0)
    }
    static func main()throws {
        let folder=FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString);try FileManager.default.createDirectory(at:folder,withIntermediateDirectories:true);defer{try? FileManager.default.removeItem(at:folder)}
        let table="项目\t数值\n心率\t72\n符号\t<>&"
        let xlsx=folder.appendingPathComponent("table.xlsx");try NoteCodec.write(table,to:xlsx)
        let read=try NoteCodec.read(xlsx);precondition(read.contains("心率\t72") && read.contains("符号\t<>&"))
        let jsonl=folder.appendingPathComponent("note.jsonl");try NoteCodec.write(table,to:jsonl);let jsonlText=try NoteCodec.read(jsonl);precondition(jsonlText==table)
        let html=folder.appendingPathComponent("note.html");try Data("<p>中文 &amp; English</p><script>DO_NOT_IMPORT</script><p>&#x4E2D;</p>".utf8).write(to:html)
        let htmlText=try NoteCodec.read(html);precondition(htmlText.contains("中文 & English") && !htmlText.contains("DO_NOT_IMPORT"))
        let pptx=folder.appendingPathComponent("slides.pptx");try zip(["ppt/slides/slide1.xml":"<p:sld xmlns:p='p' xmlns:a='a'><a:p><a:r><a:t>第一张幻灯片</a:t></a:r></a:p></p:sld>"],to:pptx);let slideText=try NoteCodec.read(pptx);precondition(slideText.contains("第一张幻灯片"))
        let odt=folder.appendingPathComponent("note.odt");try zip(["content.xml":"<office:document xmlns:office='office' xmlns:text='text'><text:p>ODT 中文正文</text:p></office:document>"],to:odt);let odtText=try NoteCodec.read(odt);precondition(odtText.contains("中文正文"))
        let bomb=folder.appendingPathComponent("bounded.odt");try zip(["content.xml":String(repeating:"x",count:16_100_000)],to:bomb)
        var rejected=false;do{_ = try NoteCodec.read(bomb)}catch{rejected=true};precondition(rejected)
        print("PASS: tabular XLSX round trip, JSONL round trip, HTML script removal/entities, PPTX/ODT extraction, decompression bound")
    }
}
