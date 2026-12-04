import SwiftUI
import UIKit
import PDFKit
import Vision
import ImageIO
import UniformTypeIdentifiers
import MedCoreCore

struct NoteError:LocalizedError {let text:String;var errorDescription:String?{text}}
struct MobileShare:Identifiable {let id=UUID();let items:[Any]}
struct MobileActivity:UIViewControllerRepresentable {
    let items:[Any]
    func makeUIViewController(context:Context)->UIActivityViewController{UIActivityViewController(activityItems:items,applicationActivities:nil)}
    func updateUIViewController(_ controller:UIActivityViewController,context:Context){}
}
@MainActor final class MobileNotebook:ObservableObject {
    @Published var text=""
    @Published var status="笔记保存在本机"
    @Published var illustrations:[URL]=[]
    @Published var share:MobileShare?
    @Published var importPreview=""
    @Published var importWarnings=""
    @Published var showingImport=false
    @Published var busy=false
    private var lastTranscript=""
    let folder:URL
    init(directory:URL?=nil){folder=directory ?? FileManager.default.urls(for:.documentDirectory,in:.userDomainMask)[0].appendingPathComponent("课堂扩屏",isDirectory:true);try? FileManager.default.createDirectory(at:folder,withIntermediateDirectories:true);text=(try? String(contentsOf:folder.appendingPathComponent("课堂笔记.txt"),encoding:.utf8)) ?? "";if let data=try? Data(contentsOf:folder.appendingPathComponent("批注快照.json")),let names=try? JSONDecoder().decode([String].self,from:data){illustrations=names.filter{$0==URL(fileURLWithPath:$0).lastPathComponent}.map{folder.appendingPathComponent($0)}}}
    func save(){do{try text.write(to:folder.appendingPathComponent("课堂笔记.txt"),atomically:true,encoding:.utf8);status="已自动保存 · \(text.count)字"}catch{status=error.localizedDescription}}
    func append(_ value:String){guard !value.isEmpty else{return};text += (text.isEmpty ? "":"\n\n")+value;save()}
    func addIllustration(_ image:UIImage){
        do{guard let data=image.pngData() else{throw NoteError(text:"无法保存批注快照")};let file=folder.appendingPathComponent("批注-"+UUID().uuidString+".png");try data.write(to:file,options:.atomic);illustrations.append(file);try JSONEncoder().encode(illustrations.map{ $0.lastPathComponent }).write(to:folder.appendingPathComponent("批注快照.json"),options:.atomic);status="已保存批注快照，图片与PDF导出时一并包含"}catch{status=error.localizedDescription}
    }
    func importImage(_ image:UIImage){guard !busy else{return};busy=true;Task{defer{busy=false};do{let text=try await Task.detached(priority:.utility){let maximum:CGFloat=4096;let scale=min(1,maximum/max(image.size.width,image.size.height));let size=CGSize(width:image.size.width*scale,height:image.size.height*scale);let format=UIGraphicsImageRendererFormat();format.scale=1;let rendered=UIGraphicsImageRenderer(size:size,format:format).image{_ in image.draw(in:CGRect(origin:.zero,size:size))};guard let cg=rendered.cgImage else{throw NoteError(text:"无法读取剪贴板图片")};return try Self.ocr(cg)}.value;importPreview=text;importWarnings="";showingImport=true}catch{status=error.localizedDescription}}}
    func updateTranscript(_ value:String,final:Bool=false,label:String="课堂声音"){
        guard !value.isEmpty else{return}
        if !lastTranscript.isEmpty,text.hasSuffix(lastTranscript){text.removeLast(lastTranscript.count);text += value}else{text += (text.isEmpty ? "":"\n\n")+"【实时转录 · "+label+"】\n"+value}
        lastTranscript=final ? "":value;save()
    }
    func commitImport(){append(importPreview);importPreview="";showingImport=false}
    func importFiles(_ urls:[URL]){guard !busy else{return};busy=true;Task{defer{busy=false};var values=[String](),warnings=[String]();var totalText=0;for url in urls.prefix(20){let access=url.startAccessingSecurityScopedResource();defer{if access{url.stopAccessingSecurityScopedResource()}};do{let data=try Data(contentsOf:url,options:.mappedIfSafe);guard data.count<=64_000_000 else{throw NoteError(text:"单个文件超过64MB")};let ext=url.pathExtension.lowercased();let value=try await Task.detached(priority:.utility){try Self.read(data,extension:ext)}.value;totalText += value.utf8.count;guard totalText<=4_000_000 else{throw NoteError(text:"可编辑文本超过本批4MB上限，请拆分导入；原文件未修改")};values.append("【\(url.lastPathComponent)】\n"+value)}catch{let warning=url.lastPathComponent+" · "+error.localizedDescription;warnings.append(warning);status="导入失败："+warning}};importWarnings=warnings.joined(separator:"\n");guard !values.isEmpty else{return};importPreview=values.joined(separator:"\n\n");showingImport=true}}
    nonisolated static func ocr(_ image:CGImage)throws->String{let request=VNRecognizeTextRequest();request.recognitionLevel = .accurate;request.recognitionLanguages=["zh-Hans","zh-Hant","en-US"];request.usesLanguageCorrection=true;try VNImageRequestHandler(cgImage:image).perform([request]);return (request.results ?? []).compactMap{$0.topCandidates(1).first?.string}.joined(separator:"\n")}
    nonisolated static func read(_ data:Data,extension ext:String)throws->String {
        if ["png","jpg","jpeg","heic","tif","tiff","webp"].contains(ext){guard let source=CGImageSourceCreateWithData(data as CFData,nil),let cg=CGImageSourceCreateThumbnailAtIndex(source,0,[kCGImageSourceCreateThumbnailFromImageAlways:true,kCGImageSourceThumbnailMaxPixelSize:4096,kCGImageSourceCreateThumbnailWithTransform:true] as CFDictionary) else{throw NoteError(text:"图片无法读取")};return try ocr(cg)}
        if ext=="pdf"{guard let pdf=PDFDocument(data:data),pdf.pageCount<=500 else{throw NoteError(text:"PDF无法读取或超过500页")};var result=[String]();for index in 0..<pdf.pageCount{try Task.checkCancellation();guard let page=pdf.page(at:index) else{continue};if let text=page.string,!text.trimmingCharacters(in:.whitespacesAndNewlines).isEmpty{result.append(text)}else{let image=page.thumbnail(of:CGSize(width:1800,height:2400),for:.mediaBox);if let cg=image.cgImage{result.append(try ocr(cg))}}};return result.joined(separator:"\n\n")}
        if ["docx","xlsx"].contains(ext){return try OfficeDocumentCodec.read(data,kind:ext)}
        if ["pages","numbers"].contains(ext),let pdf=try OfficeDocumentCodec.pagesPreview(data){return try read(pdf,extension:"pdf")}
        if ["rtf","html","htm"].contains(ext){return try NSAttributedString(data:data,options:[.documentType:ext=="rtf" ? NSAttributedString.DocumentType.rtf:NSAttributedString.DocumentType.html],documentAttributes:nil).string}
        if ext=="json",let object=try? JSONSerialization.jsonObject(with:data){if let own=object as? [String:Any],own["format"] as? String=="ScreenLensNotes/1",let value=own["text"] as? String{return value};if let pretty=try? JSONSerialization.data(withJSONObject:object,options:[.prettyPrinted,.sortedKeys]),let text=String(data:pretty,encoding:.utf8){return text}}
        guard ["txt","md","csv","tsv","json","jsonl","xml","tex","gift"].contains(ext) else{throw NoteError(text:"此格式尚不能直接解析，请在原应用导出PDF、RTF或文本后导入")}
        for encoding in [String.Encoding.utf8,.utf16,.utf16LittleEndian,.utf16BigEndian,.windowsCP1252]{if let text=String(data:data,encoding:encoding){return text}}
        throw NoteError(text:"无法识别文件编码")
    }
    func export(_ ext:String){guard !busy else{return};do{let file=folder.appendingPathComponent("课堂笔记-"+String(UUID().uuidString.prefix(8))+"."+ext);let data:Data
        switch ext {
        case "docx":data=try OfficeDocumentCodec.word(text)
        case "xlsx":data=try OfficeDocumentCodec.spreadsheet(text)
        case "pdf":data=pdfData()
        case "png":let files=try writeImagePages()+illustrations;share=MobileShare(items:files);status="已导出\(files.count)张图片，可隔空投送";return
        case "rtf":let value=NSAttributedString(string:text,attributes:[.font:UIFont.systemFont(ofSize:16)]);data=try value.data(from:NSRange(location:0,length:value.length),documentAttributes:[.documentType:NSAttributedString.DocumentType.rtf])
        case "json":data=try JSONSerialization.data(withJSONObject:["format":"ScreenLensNotes/1","text":text],options:[.prettyPrinted])
        case "jsonl":data=try text.components(separatedBy:.newlines).map{line in String(data:try JSONSerialization.data(withJSONObject:["text":line]),encoding:.utf8)!}.joined(separator:"\n").data(using:.utf8)!
        case "csv":data=("note\r\n\""+text.replacingOccurrences(of:"\"",with:"\"\"")+"\"\r\n").data(using:.utf8)!
        case "tsv":data=text.data(using:.utf8)!
        default:data=text.data(using:.utf8)!
        };try data.write(to:file,options:.atomic);share=MobileShare(items:[file]);status="已导出，可存入文件或隔空投送"
    }catch{status=error.localizedDescription}}
    private func layoutPages(size:CGSize,font:UIFont)->(NSTextStorage,NSLayoutManager,[NSRange]) {
        let storage=NSTextStorage(string:text.isEmpty ? " ":text,attributes:[.font:font,.foregroundColor:UIColor.black])
        let manager=NSLayoutManager();storage.addLayoutManager(manager)
        var ranges=[NSRange]();var location=0
        repeat {let container=NSTextContainer(size:size);container.lineFragmentPadding=0;manager.addTextContainer(container);let range=manager.glyphRange(for:container);guard range.length>0 else{break};ranges.append(range);location=NSMaxRange(range)} while location<manager.numberOfGlyphs
        return (storage,manager,ranges)
    }
    private func pdfData()->Data{
        let (storage,manager,ranges)=layoutPages(size:CGSize(width:523,height:770),font:.systemFont(ofSize:15))
        let renderer=UIGraphicsPDFRenderer(bounds:CGRect(x:0,y:0,width:595,height:842))
        return withExtendedLifetime(storage){renderer.pdfData{context in for range in ranges{context.beginPage();manager.drawBackground(forGlyphRange:range,at:CGPoint(x:36,y:36));manager.drawGlyphs(forGlyphRange:range,at:CGPoint(x:36,y:36))};for file in illustrations{if let image=UIImage(contentsOfFile:file.path){context.beginPage();let scale=min(523/image.size.width,770/image.size.height);let size=CGSize(width:image.size.width*scale,height:image.size.height*scale);image.draw(in:CGRect(x:(595-size.width)/2,y:(842-size.height)/2,width:size.width,height:size.height))}}}}
    }
    private func writeImagePages()throws->[URL]{
        let (storage,manager,ranges)=layoutPages(size:CGSize(width:1120,height:1500),font:.systemFont(ofSize:26))
        let format=UIGraphicsImageRendererFormat();format.scale=1;format.opaque=true
        return try withExtendedLifetime(storage){try ranges.enumerated().map{index,range in
            try autoreleasepool {
                let image=UIGraphicsImageRenderer(size:CGSize(width:1200,height:1580),format:format).image{ctx in UIColor.white.setFill();ctx.fill(CGRect(x:0,y:0,width:1200,height:1580));manager.drawBackground(forGlyphRange:range,at:CGPoint(x:40,y:40));manager.drawGlyphs(forGlyphRange:range,at:CGPoint(x:40,y:40))}
                guard let data=image.pngData() else{throw NoteError(text:"图片生成失败")}
                let file=folder.appendingPathComponent("课堂笔记-"+UUID().uuidString+"-\(index+1).png")
                try data.write(to:file,options:.atomic);return file
            }
        }}
    }

}

struct MobileNotesPage:View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var notes:MobileNotebook
    @ObservedObject private var shortcuts=MobileShortcuts.shared
    @State private var importing=false
    @State private var correction=false
    var body:some View {
        let _ = interfaceLocale
        VStack(alignment:.leading){ScrollView(.horizontal,showsIndicators:false){HStack(spacing:12){Button("导入"){importing=true}.keyboardShortcut(shortcuts.shortcut("import"));Menu("导出 / 隔空投送"){ForEach(["docx","xlsx","txt","rtf","pdf","png","csv","tsv","json","jsonl"],id:\.self){ext in Button(ext.uppercased()){notes.export(ext)}}};Button("复制"){UIPasteboard.general.string=notes.text};Button("AI校对"){correction=true}.disabled(notes.text.isEmpty);Button("隔空投送"){notes.share=MobileShare(items:[notes.text])}.disabled(notes.text.isEmpty)}.font(.subheadline).padding(.vertical,4)}
        MobileNoteEditor(text:$notes.text,importFiles:notes.importFiles,importImage:notes.importImage).onChange(of:notes.text){_,_ in notes.save()}.overlay(RoundedRectangle(cornerRadius:8).stroke(.quaternary))
            .dropDestination(for:URL.self){urls,_ in notes.importFiles(urls);return !urls.isEmpty}
            .onDrop(of:[UTType.image.identifier],isTargeted:nil){providers in
                guard let provider=providers.first,let type=provider.registeredTypeIdentifiers.first(where:{UTType($0)?.conforms(to:.image)==true}) else{return false}
                _ = provider.loadDataRepresentation(forTypeIdentifier:type){data,_ in guard let data,let image=UIImage(data:data) else{return};Task{@MainActor in notes.importImage(image)}}
                return true
            }
        Text(L(notes.status)).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
    }.padding(10).fileImporter(isPresented:$importing,allowedContentTypes:[.data,.image,.pdf,.text],allowsMultipleSelection:true){result in switch result{case .success(let urls):notes.importFiles(urls);case .failure(let error):notes.status=error.localizedDescription}}
    .sheet(isPresented:$correction){MobileAIProofreader(notes:notes)}
    .sheet(isPresented:$notes.showingImport){NavigationStack{VStack{if !notes.importWarnings.isEmpty{ScrollView{Text(notes.importWarnings).font(.caption).foregroundStyle(.orange).textSelection(.enabled)}.frame(maxHeight:100)};TextEditor(text:$notes.importPreview)}.padding().navigationTitle("导入预览").toolbar{ToolbarItem(placement:.cancellationAction){Button("取消"){notes.importPreview="";notes.showingImport=false}};ToolbarItem(placement:.confirmationAction){Button("加入笔记"){notes.commitImport()}}}}}
    }
}
