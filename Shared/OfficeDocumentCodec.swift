import Foundation
#if canImport(FoundationXML)
import FoundationXML
#endif
import zlib

public enum OfficeDocumentError:LocalizedError {
    case invalid(String)
    public var errorDescription:String?{if case .invalid(let value)=self{return value};return nil}
}
/// Bounded ZIP/XML reader and interoperable Word/Excel exports, shared by native platforms.
public enum OfficeDocumentCodec {
    private static func escaped(_ value:String)->String{value.replacingOccurrences(of:"&",with:"&amp;").replacingOccurrences(of:"<",with:"&lt;").replacingOccurrences(of:">",with:"&gt;").replacingOccurrences(of:"\"",with:"&quot;")}
    private static func valid(_ text:String)throws{guard !text.unicodeScalars.contains(where:{$0.value<32 && ![9,10,13].contains($0.value)}) else{throw OfficeDocumentError.invalid("文本包含XML不支持的控制字符")}}
    private static func little(_ number:UInt32,count:Int)->Data{Data((0..<count).map{UInt8((number >> ($0*8)) & 255)})}
    private static func number(_ data:Data,_ offset:Int,_ count:Int)throws->UInt32{guard offset>=0,count<=4,offset+count<=data.count else{throw OfficeDocumentError.invalid("ZIP目录越界")};return (0..<count).reduce(0){$0|UInt32(data[offset+$1])<<($1*8)}}
    private static func crc(_ data:Data)->UInt32{data.withUnsafeBytes{bytes in UInt32(crc32(0,bytes.baseAddress?.assumingMemoryBound(to:Bytef.self),uInt(data.count)))}}
    private static func zip(_ entries:[(String,Data)])throws->Data {
        var result=Data(),directory=Data()
        for (name,data) in entries{let name=Data(name.utf8);guard name.count<65536,data.count<=32_000_000 else{throw OfficeDocumentError.invalid("文档内容过大")};let offset=UInt32(result.count),size=UInt32(data.count),checksum=crc(data)
            for part in [little(0x04034b50,count:4),little(20,count:2),little(0x800,count:2),little(0,count:2),little(0,count:4),little(checksum,count:4),little(size,count:4),little(size,count:4),little(UInt32(name.count),count:2),little(0,count:2),name,data] as [Data]{result.append(part)}
            for part in [little(0x02014b50,count:4),little(20,count:2),little(20,count:2),little(0x800,count:2),little(0,count:2),little(0,count:4),little(checksum,count:4),little(size,count:4),little(size,count:4),little(UInt32(name.count),count:2),little(0,count:2),little(0,count:2),little(0,count:2),little(0,count:2),little(0,count:4),little(offset,count:4),name] as [Data]{directory.append(part)}
        }
        let offset=UInt32(result.count);result += directory;result += little(0x06054b50,count:4)+little(0,count:4)+little(UInt32(entries.count),count:2)+little(UInt32(entries.count),count:2)+little(UInt32(directory.count),count:4)+little(offset,count:4)+little(0,count:2);return result
    }
    private static func entries(_ data:Data)throws->[String:Data]{
        guard data.count>=22,data.count<=64_000_000 else{throw OfficeDocumentError.invalid("ZIP文件为空或超过64MB")}
        let lower=max(0,data.count-65557)
        guard let end=stride(from:data.count-22,through:lower,by:-1).first(where:{(try? number(data,$0,4))==0x06054b50 && Int((try? number(data,$0+20,2)) ?? 0)+$0+22==data.count}) else{throw OfficeDocumentError.invalid("找不到文档ZIP目录")}
        let count=Int(try number(data,end+10,2));guard count<=10000 else{throw OfficeDocumentError.invalid("ZIP条目过多")}
        var offset=Int(try number(data,end+16,4)),result=[String:Data](),total=0
        for _ in 0..<count{guard try number(data,offset,4)==0x02014b50 else{throw OfficeDocumentError.invalid("ZIP目录损坏")};let flags=try number(data,offset+8,2),method=try number(data,offset+10,2),checksum=try number(data,offset+16,4),compressed=Int(try number(data,offset+20,4)),size=Int(try number(data,offset+24,4)),nameSize=Int(try number(data,offset+28,2)),extra=Int(try number(data,offset+30,2)),comment=Int(try number(data,offset+32,2)),local=Int(try number(data,offset+42,4));guard offset+46+nameSize<=data.count,size<=32_000_000,flags&1==0 else{throw OfficeDocumentError.invalid("加密、过大或越界的ZIP条目")};let name=String(decoding:data[(offset+46)..<(offset+46+nameSize)],as:UTF8.self);offset += 46+nameSize+extra+comment
            // Extract only textual office payloads and Pages previews, never executable content.
            guard name=="word/document.xml" || name=="xl/sharedStrings.xml" || name=="xl/workbook.xml" || name.hasPrefix("xl/worksheets/") && name.hasSuffix(".xml") || name.lowercased().hasSuffix("preview.pdf") else{continue}
            guard try number(data,local,4)==0x04034b50 else{throw OfficeDocumentError.invalid("ZIP条目头损坏")};let start=local+30+Int(try number(data,local+26,2))+Int(try number(data,local+28,2));guard compressed>=0,start>=0,start+compressed<=data.count else{throw OfficeDocumentError.invalid("ZIP条目数据越界")};total += size;guard total<=64_000_000 else{throw OfficeDocumentError.invalid("解压内容超过64MB")};let compressedData=Data(data[start..<(start+compressed)]);let value:Data
            if method==0{value=compressedData}else if method==8{value=try inflateRaw(compressedData,size:size)}else{throw OfficeDocumentError.invalid("不支持此ZIP压缩格式")}
            guard value.count==size,crc(value)==checksum else{throw OfficeDocumentError.invalid("ZIP校验失败")};result[name]=value
        };return result
    }
    private static func inflateRaw(_ data:Data,size:Int)throws->Data{var stream=z_stream();guard inflateInit2_(&stream,-MAX_WBITS,ZLIB_VERSION,Int32(MemoryLayout<z_stream>.size))==Z_OK else{throw OfficeDocumentError.invalid("无法初始化文档解压")};defer{inflateEnd(&stream)};var output=Data(count:max(1,size));let outputSize=output.count;let status=data.withUnsafeBytes{source in output.withUnsafeMutableBytes{destination in stream.next_in=UnsafeMutablePointer(mutating:source.baseAddress?.assumingMemoryBound(to:Bytef.self));stream.avail_in=uInt(data.count);stream.next_out=destination.baseAddress?.assumingMemoryBound(to:Bytef.self);stream.avail_out=uInt(outputSize);return inflate(&stream,Z_FINISH)}};guard status==Z_STREAM_END,Int(stream.total_out)==size,Int(stream.total_in)==data.count else{throw OfficeDocumentError.invalid("ZIP解压失败或长度不符")};return Data(output.prefix(size))}
    public static func word(_ text:String)throws->Data{try valid(text);let paragraphs=text.components(separatedBy:.newlines).map{"<w:p><w:r><w:t xml:space=\"preserve\">"+escaped($0)+"</w:t></w:r></w:p>"}.joined();let document="<?xml version=\"1.0\" encoding=\"UTF-8\"?><w:document xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\"><w:body>"+paragraphs+"<w:sectPr/></w:body></w:document>";return try zip([("[Content_Types].xml",Data("<Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\"><Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/><Override PartName=\"/word/document.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml\"/></Types>".utf8)),("_rels/.rels",Data("<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\"><Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument\" Target=\"word/document.xml\"/></Relationships>".utf8)),("word/document.xml",Data(document.utf8))])}
    public static func spreadsheet(_ text:String)throws->Data{try valid(text);let rows=text.components(separatedBy:.newlines).enumerated().map{index,line in "<row r=\"\(index+1)\">"+line.components(separatedBy:"\t").enumerated().map{column,value in "<c r=\"\(columnName(column))\(index+1)\" t=\"inlineStr\"><is><t xml:space=\"preserve\">\(escaped(value))</t></is></c>"}.joined()+"</row>"}.joined();return try zip([("[Content_Types].xml",Data("<Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\"><Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/><Default Extension=\"xml\" ContentType=\"application/xml\"/><Override PartName=\"/xl/workbook.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml\"/><Override PartName=\"/xl/worksheets/sheet1.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml\"/></Types>".utf8)),("_rels/.rels",Data("<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\"><Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument\" Target=\"xl/workbook.xml\"/></Relationships>".utf8)),("xl/workbook.xml",Data("<workbook xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\" xmlns:r=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships\"><sheets><sheet name=\"课堂笔记\" sheetId=\"1\" r:id=\"rId1\"/></sheets></workbook>".utf8)),("xl/_rels/workbook.xml.rels",Data("<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\"><Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet\" Target=\"worksheets/sheet1.xml\"/></Relationships>".utf8)),("xl/worksheets/sheet1.xml",Data("<worksheet xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\"><sheetData>\(rows)</sheetData></worksheet>".utf8))])}
    private static func columnName(_ index:Int)->String{var value=index+1,result="";while value>0{value -= 1;result=String(UnicodeScalar(65+value%26)!)+result;value /= 26};return result}
    public static func read(_ data:Data,kind:String)throws->String{let files=try entries(data);if kind=="docx"{guard let xml=files["word/document.xml"] else{throw OfficeDocumentError.invalid("Word文件缺少正文")};let parser=TextParser(mode:"word");try parser.parse(xml);var text=parser.text;if text.hasSuffix("\n"){text.removeLast()};return text};if kind=="xlsx"{let strings=TextParser(mode:"strings");if let xml=files["xl/sharedStrings.xml"]{try strings.parse(xml)};var result=[String]();for name in files.keys.filter({$0.hasPrefix("xl/worksheets/")}).sorted(){let sheet=TextParser(mode:"sheet",strings:strings.strings);try sheet.parse(files[name]!);var text=sheet.text;if text.hasSuffix("\n"){text.removeLast()};result.append(text)};guard !result.isEmpty else{throw OfficeDocumentError.invalid("表格没有可读取的工作表")};return result.joined(separator:"\n\n")};throw OfficeDocumentError.invalid("不支持此Office格式")}
    public static func pagesPreview(_ data:Data)throws->Data?{try entries(data).first(where:{$0.key.lowercased().hasSuffix("preview.pdf")})?.value}
    private final class TextParser:NSObject,XMLParserDelegate {
        var text="",strings:[String]=[]
        let mode:String
        private var reading=false
        private var value="",cellType="",stringValue=""
        private var cellColumn=0,rowColumn=0
        private var failure:Error?
        init(mode:String,strings:[String]=[]){self.mode=mode;self.strings=strings}
        func parse(_ data:Data)throws{let parser=XMLParser(data:data);parser.shouldResolveExternalEntities=false;parser.delegate=self;guard parser.parse(),failure==nil else{throw failure ?? parser.parserError ?? OfficeDocumentError.invalid("文档XML无法解析")}}
        func parser(_ parser:XMLParser,didStartElement name:String,namespaceURI:String?,qualifiedName:String?,attributes:[String:String]){let tag=name.components(separatedBy:":").last ?? name
            if mode=="word"{if tag=="t"{reading=true}else if tag=="tab"{text += "\t"}else if tag=="br"{text += "\n"};return}
            if mode=="strings"{if tag=="si"{stringValue=""};if tag=="t"{reading=true};return}
            if tag=="row"{rowColumn=0}
            if tag=="c"{value="";cellType=attributes["t"] ?? "";let letters=(attributes["r"] ?? "A1").prefix{("A"..."Z").contains(String($0))};if letters.count>3{failure=OfficeDocumentError.invalid("表格列引用无效");parser.abortParsing();return};cellColumn=letters.reduce(0){$0*26+Int($1.asciiValue ?? 65)-64}-1;if cellColumn>16383{failure=OfficeDocumentError.invalid("表格列数超出限制");parser.abortParsing()}}
            if tag=="v" || tag=="t"{reading=true}
        }
        func parser(_ parser:XMLParser,foundInternalEntityDeclarationWithName name:String,value:String?){failure=OfficeDocumentError.invalid("不允许文档XML实体声明");parser.abortParsing()}
        func parser(_ parser:XMLParser,foundCharacters string:String){guard reading else{return};if text.utf8.count+stringValue.utf8.count+value.utf8.count+string.utf8.count>32_000_000{failure=OfficeDocumentError.invalid("文档展开文本过大");parser.abortParsing();return};if mode=="word"{text += string}else if mode=="strings"{stringValue += string}else{value += string}}
        func parser(_ parser:XMLParser,didEndElement name:String,namespaceURI:String?,qualifiedName:String?){let tag=name.components(separatedBy:":").last ?? name
            if tag=="t" || tag=="v"{reading=false}
            if mode=="word"{if tag=="p"{text += "\n"};if tag=="tc"{text += "\t"};return}
            if mode=="strings"{if tag=="si"{strings.append(stringValue)};return}
            if tag=="c"{guard text.utf8.count+max(0,cellColumn-rowColumn)+value.utf8.count<32_000_000 else{failure=OfficeDocumentError.invalid("表格展开文本过大");parser.abortParsing();return};let gaps=max(0,cellColumn-rowColumn);text += String(repeating:"\t",count:gaps)+(cellType=="s" ? Int(value).flatMap{strings.indices.contains($0) ? strings[$0]:nil} ?? value:value);rowColumn=cellColumn;rowColumn += 1;text += "\t"}
            if tag=="row"{if text.hasSuffix("\t"){text.removeLast()};text += "\n"}
        }
    }
}
