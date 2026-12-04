import Foundation

/// Text-only document adapters. No macros, formulas, scripts or embedded objects are executed.
enum StructuredNoteImport {
    static func zipText(_ url:URL,_ entry:String,optional:Bool=false)throws->String {
        let process=Process();process.executableURL=URL(fileURLWithPath:"/usr/bin/unzip");process.arguments=entry=="@list" ? ["-Z","-1",url.path] : ["-p",url.path,entry]
        let pipe=Pipe();process.standardOutput=pipe;process.standardError=FileHandle.nullDevice;try process.run()
        var output=Data()
        while let chunk=try pipe.fileHandleForReading.read(upToCount:65536),!chunk.isEmpty {
            if Task.isCancelled{process.terminate();throw CancellationError()}
            output.append(chunk)
            if output.count>16_000_000{process.terminate();throw NoteError(text:"压缩文档展开内容超过16MB安全限制，请拆分导入")}
        }
        process.waitUntilExit()
        if process.terminationStatus != 0{if optional{return ""};throw NoteError(text:"无法读取压缩文档内容："+entry)}
        guard let text=String(data:output,encoding:.utf8) else{throw NoteError(text:"文档XML不是UTF-8")};return text
    }
    static func parse(_ text:String,delegate:XMLParserDelegate)throws {
        let parser=XMLParser(data:Data(text.utf8));parser.shouldResolveExternalEntities=false;parser.delegate=delegate
        guard parser.parse() else{throw NoteError(text:"文档XML损坏："+(parser.parserError?.localizedDescription ?? ""))}
    }
    final class TextXML:NSObject,XMLParserDelegate {
        let textTags:Set<String>;let blockTags:Set<String>
        var depth=0;var text=""
        init(textTags:Set<String>,blockTags:Set<String>){self.textTags=textTags;self.blockTags=blockTags}
        func parser(_ parser:XMLParser,didStartElement name:String,namespaceURI:String?,qualifiedName:String?,attributes:[String:String]){if textTags.contains(name){depth += 1};if name=="text:tab"{text+="\t"};if name=="text:line-break"{text+="\n"}}
        func parser(_ parser:XMLParser,foundCharacters string:String){if depth>0{text+=string}}
        func parser(_ parser:XMLParser,didEndElement name:String,namespaceURI:String?,qualifiedName:String?){if textTags.contains(name){depth=max(0,depth-1)};if blockTags.contains(name){text+="\n"}}
    }
    final class SharedStrings:NSObject,XMLParserDelegate {
        var values:[String]=[];var current="";var reading=false
        func parser(_ parser:XMLParser,didStartElement name:String,namespaceURI:String?,qualifiedName:String?,attributes:[String:String]){if name=="si"{current=""};if name=="t"{reading=true}}
        func parser(_ parser:XMLParser,foundCharacters value:String){if reading{current+=value}}
        func parser(_ parser:XMLParser,didEndElement name:String,namespaceURI:String?,qualifiedName:String?){if name=="t"{reading=false};if name=="si"{values.append(current)}}
    }
    final class Sheet:NSObject,XMLParserDelegate {
        let shared:[String];var rows:[String]=[];var cells:[Int:String]=[:];var column=0;var kind="";var value="";var reading=false
        init(shared:[String]){self.shared=shared}
        func parser(_ parser:XMLParser,didStartElement name:String,namespaceURI:String?,qualifiedName:String?,attributes:[String:String]){
            if name=="row"{cells=[:]}
            if name=="c"{kind=attributes["t"] ?? "";value="";column=0;for scalar in (attributes["r"] ?? "A").unicodeScalars{if scalar.value>=65 && scalar.value<=90{column=column*26+Int(scalar.value-64)}else{break}};column=max(0,min(column-1,16383))}
            if name=="v" || name=="t"{reading=true}
        }
        func parser(_ parser:XMLParser,foundCharacters string:String){if reading{value+=string}}
        func parser(_ parser:XMLParser,didEndElement name:String,namespaceURI:String?,qualifiedName:String?){
            if name=="v" || name=="t"{reading=false}
            if name=="c"{var output=value;if kind=="s",let index=Int(value),shared.indices.contains(index){output=shared[index]};cells[column]=output.replacingOccurrences(of:"\t",with:" ").replacingOccurrences(of:"\n",with:" ↵ ")}
            if name=="row",let last=cells.keys.max(){rows.append((0...last).map{cells[$0] ?? ""}.joined(separator:"\t"));if rows.count>50000{parser.abortParsing()}}
        }
    }
    static func read(_ url:URL)throws->String {
        try Task.checkCancellation()
        switch url.pathExtension.lowercased(){
        case "xlsx":
            let names=try zipText(url,"@list").components(separatedBy:.newlines)
            let shared=SharedStrings();let strings=try zipText(url,"xl/sharedStrings.xml",optional:true);if !strings.isEmpty{try parse(strings,delegate:shared)}
            let sheets=names.filter{$0.range(of:"^xl/worksheets/sheet[0-9]+\\.xml$",options:.regularExpression) != nil}.sorted{$0.localizedStandardCompare($1) == .orderedAscending}
            guard !sheets.isEmpty,sheets.count<=100 else{throw NoteError(text:"Excel没有可读工作表或超过100张表")}
            return try sheets.map{path in try Task.checkCancellation();let sheet=Sheet(shared:shared.values);try parse(zipText(url,path),delegate:sheet);return "【"+URL(fileURLWithPath:path).deletingPathExtension().lastPathComponent+"】\n"+sheet.rows.joined(separator:"\n")}.joined(separator:"\n\n")
        case "pptx":
            let slides=try zipText(url,"@list").components(separatedBy:.newlines).filter{$0.range(of:"^ppt/slides/slide[0-9]+\\.xml$",options:.regularExpression) != nil}.sorted{$0.localizedStandardCompare($1) == .orderedAscending}
            guard slides.count<=500 else{throw NoteError(text:"幻灯片超过500页")}
            return try slides.enumerated().map{index,path in try Task.checkCancellation();let text=TextXML(textTags:["a:t"],blockTags:["a:p"]);try parse(zipText(url,path),delegate:text);return "【Slide \(index+1)】\n"+text.text}.joined(separator:"\n\n")
        case "odt":let text=TextXML(textTags:["text:p","text:h"],blockTags:["text:p","text:h","table:table-row"]);try parse(zipText(url,"content.xml"),delegate:text);return text.text
        case "html","htm":
            var text=try String(contentsOf:url,encoding:.utf8)
            text=text.replacingOccurrences(of:"(?is)<(script|style)\\b[^>]*>.*?</\\1\\s*>",with:"",options:.regularExpression)
            text=text.replacingOccurrences(of:"(?i)<br\\s*/?>|</(?:p|div|h[1-6]|tr|li)\\s*>",with:"\n",options:.regularExpression).replacingOccurrences(of:"(?i)</t[dh]\\s*>",with:"\t",options:.regularExpression)
            text=text.replacingOccurrences(of:"<[^>]+>",with:"",options:.regularExpression)
            let expression=try NSRegularExpression(pattern:"&#(x[0-9a-fA-F]+|[0-9]+);")
            for match in expression.matches(in:text,range:NSRange(text.startIndex...,in:text)).reversed(){guard let range=Range(match.range,in:text),let valueRange=Range(match.range(at:1),in:text) else{continue};let value=String(text[valueRange]);let code=value.hasPrefix("x") ? UInt32(value.dropFirst(),radix:16) : UInt32(value);if let code,let scalar=UnicodeScalar(code){text.replaceSubrange(range,with:String(scalar))}}
            for (key,value) in [("&nbsp;"," "),("&lt;","<"),("&gt;",">"),("&quot;","\""),("&apos;","'"),("&amp;","&")]{text=text.replacingOccurrences(of:key,with:value)}
            return text
        default:throw NoteError(text:"不支持的结构化文档")
        }
    }
}
