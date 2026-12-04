import SwiftUI
import MedCoreCore
import UniformTypeIdentifiers
import NaturalLanguage

@MainActor final class MobileMedCore:ObservableObject {
    @Published var questions:[Question]=[]
    @Published var knowledge:[KnowledgePoint]=[]
    @Published var status="在本机导入 MedCore 题库或知识点文件"
    @Published var busy=false
    let store:Store?
    init(){let folder=FileManager.default.urls(for:.documentDirectory,in:.userDomainMask)[0].appendingPathComponent("MedCore");store=try? Store(directory:folder)}
    func search(_ text:String)async {guard let store else{status="MedCore数据库无法打开";return};busy=true;defer{busy=false};do{let books=try await store.textbooks();var questions=[Question](),points=try await store.privateKnowledge(search:text);for book in books{try Task.checkCancellation();if questions.count<200{questions += try await store.browse(textbook:book,search:text)};if !book.hasPrefix("私人 · "),points.count<200{points += try await store.publicKnowledge(textbook:book,search:text)}};self.questions=Array(questions.prefix(200));knowledge=Array(points.prefix(200));status="\(knowledge.count)个知识点 · \(self.questions.count)道题 · 答题和错题保存在本机 MedCore 数据库"}catch{status=error.localizedDescription}}
    func importFiles(_ urls:[URL],knowledge:Bool)async{guard let store,!busy else{return};busy=true;defer{busy=false};do{var count=0;for url in urls.prefix(20){let access=url.startAccessingSecurityScopedResource();defer{if access{url.stopAccessingSecurityScopedResource()}};let data=try Data(contentsOf:url,options:.mappedIfSafe);guard data.count<64_000_000 else{throw NoteError(text:"单个文件超过64MB")};if knowledge{let values=try KnowledgeExchange.decode(data,format:url.pathExtension.lowercased());count += try await store.importKnowledge(values)}else{guard let format=QuestionExchange.Format(rawValue:url.pathExtension.lowercased()) else{throw NoteError(text:"请导入MedCore导出的JSON、JSONL、CSV、TSV或文本题库")};let values=try QuestionExchange.decode(data,format:format);count += try await store.importQuestions(values)}};status="已导入\(count)条；原始文件保留"}catch{status=error.localizedDescription}}
    func saveNote(_ text:String)async{guard let store else{return};do{let values=try KnowledgeExchange.decode(Data(text.utf8),format:"txt");let count=try await store.importKnowledge(values);status="已保存\(count)个私人知识点"}catch{status=error.localizedDescription}}
    func export(knowledge:Bool)async throws->URL{guard let store else{throw NoteError(text:"数据库无法打开")};let folder=FileManager.default.urls(for:.documentDirectory,in:.userDomainMask)[0];let file=folder.appendingPathComponent((knowledge ? "MedCore知识点":"MedCore题库")+"-"+UUID().uuidString+".json");let data:Data;if knowledge{var values=[KnowledgePoint]();var cursor="";while true{let page=try await store.privateKnowledge(after:cursor);guard let last=page.last else{break};values += page;guard last.id != cursor else{break};cursor=last.id};data=try JSONEncoder().encode(values)}else{var values=[ExchangeQuestion]();for book in try await store.textbooks(){var cursor:Int64=0;while true{let page=try await store.browse(textbook:book,after:cursor);guard let last=page.last else{break};for q in page{values.append(ExchangeQuestion(question:q))};guard last.localID != cursor else{break};cursor=last.localID}};data=try JSONEncoder().encode(values)};try data.write(to:file,options:.atomic);return file}
}

struct MobileLibraryPage:View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var library:MobileMedCore
    @ObservedObject var notes:MobileNotebook
    let knowledge:Bool
    @State private var query=""
    @State private var importing=false
    @State private var refresh=UUID()
    @State private var current=0
    var body:some View{
        let _ = interfaceLocale
        VStack(alignment:.leading){HStack{TextField("搜索关键词",text:$query).textFieldStyle(.roundedBorder).onSubmit{refresh=UUID();current=0};Button("搜索"){refresh=UUID();current=0}}
        HStack{Button("导入"){importing=true};Button("导出 / 隔空投送"){Task{do{notes.share=MobileShare(items:[try await library.export(knowledge:knowledge)])}catch{library.status=error.localizedDescription}}};if knowledge{Button("笔记存为知识点"){Task{await library.saveNote(notes.text);refresh=UUID()}}.disabled(notes.text.isEmpty)}}
        Text(L(library.status)).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
        ScrollView{LazyVStack(alignment:.leading,spacing:14){if knowledge{ForEach(library.knowledge){point in DisclosureGroup(point.title){Text(point.body).textSelection(.enabled);Text(point.textbook).font(.caption);Button("加入课堂笔记"){notes.append(point.title+"\n"+point.body)};MobileAIExplanation(title:point.title,prompt:point.title+"\n"+point.body,notes:notes)}}}else if library.questions.indices.contains(current){let q=library.questions[current];MobileQuestionCard(question:q,store:library.store,notes:notes,next:current+1<library.questions.count ? {current += 1}:nil).id(q.id);HStack{Button("上一题"){current=max(0,current-1)}.disabled(current==0);Text("\(current+1) / \(library.questions.count)");Spacer();Button("下一题"){current=min(library.questions.count-1,current+1)}.disabled(current+1>=library.questions.count)}}}}
    }.padding(10).task(id:query+refresh.uuidString){try? await Task.sleep(for:.milliseconds(300));guard !Task.isCancelled else{return};await library.search(query)}.fileImporter(isPresented:$importing,allowedContentTypes:[.data],allowsMultipleSelection:true){result in if case .success(let urls)=result{Task{await library.importFiles(urls,knowledge:knowledge);refresh=UUID()}}}}
}
struct MobileQuestionCard:View {
    @Environment(\.locale) private var interfaceLocale
    let question:Question
    let store:Store?
    @ObservedObject var notes:MobileNotebook
    var next:(()->Void)?
    @State private var selected:Set<Int>=[]
    @State private var response=""
    @State private var correct:Bool?
    @State private var busy=false
    @State private var status=""
    @State private var started=Date()
    private var objective:Bool{["单选","多选","判断"].contains(question.kind)}
    var body:some View{
        let _ = interfaceLocale
        VStack(alignment:.leading,spacing:12){Text(question.prompt).font(.headline).textSelection(.enabled);Text(question.textbook+" · "+L(question.kind)).font(.caption)
        ForEach(question.options.indices,id:\.self){index in Button{guard correct==nil else{return};if ["单选","判断"].contains(question.kind){selected=[index]}else if selected.contains(index){selected.remove(index)}else{selected.insert(index)}}label:{HStack{Image(systemName:selected.contains(index) ? "checkmark.circle.fill":"circle");Text(question.options[index]).multilineTextAlignment(.leading);Spacer()}}.disabled(correct != nil || busy).buttonStyle(.bordered)}
        if objective{Button(correct==nil ? L("提交 ↵"):L("下一题 ↵")){if correct==nil{submit(nil)}else{next?()}}.keyboardShortcut(.return,modifiers:[]).disabled(busy || (correct==nil && selected.isEmpty) || (correct != nil && next==nil))}else{TextEditor(text:$response).frame(height:100);if !response.isEmpty{Text(question.answerText ?? question.explanation).textSelection(.enabled);HStack{Button("自评正确"){submit(true)};Button("自评错误"){submit(false)}}}}
        Button { shareQuestion() } label: { Label("投送题目", systemImage: "square.and.arrow.up") }
        if let correct{Text(correct ? L("回答正确，已记录"):L("已加入错题本")).foregroundStyle(correct ? .green:.orange);Text(question.explanation).textSelection(.enabled);MobileAIExplanation(title:question.prompt,prompt:"题目：\(question.prompt)\n选项：\(question.options)\n参考答案索引（从0开始）：\(question.answerIndices ?? [question.answer])\n我的答案索引：\(selected.sorted())\n补充作答：\(response)\n参考解析：\(question.explanation)",notes:notes)}
        Text(L(status)).font(.caption).foregroundStyle(.secondary)
    }}
    private func shareQuestion() {
        do {
            let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            let url = folder.appendingPathComponent("MedCore题目.json")
            try JSONEncoder().encode([ExchangeQuestion(question: question)]).write(to: url, options: .atomic)
            notes.share = MobileShare(items: [url])
        } catch { status = error.localizedDescription }
    }
    private func submit(_ review:Bool?){guard let store,!busy,correct==nil else{return};busy=true;Task{defer{busy=false};do{if question.kind=="单选"{guard let choice=selected.first else{return};try await store.recordAnswer(question,choice:choice,elapsed:Date().timeIntervalSince(started));correct=choice==question.answer}else{let value=try await store.recordStructuredAnswer(question,selected:Array(selected),text:response,selfReviewed:review,elapsed:Date().timeIntervalSince(started));if !value{try await store.addMistake(question.id)};correct=value}}catch{status=error.localizedDescription}}}
}

@MainActor final class MobileLearning:ObservableObject {
    @Published var query=""
    @Published var points:[KnowledgePoint]=[]
    @Published var questions:[Question]=[]
    @Published var status="识别课堂关键词，匹配本机MedCore知识点与题目"
    @Published var busy=false
    @Published var hold=false
    private var lastSubmitted:String?
    private var lastOCR=""
    func submit(_ store:Store?)async{guard !busy else{return};if lastSubmitted==query{query="";lastSubmitted=nil;points=[];questions=[];status="搜索已清空，可输入新内容";return};lastSubmitted=query;await lookup(query,store:store)}
    private static func terms(_ text:String)->[String]{
        let tokenizer=NLTokenizer(unit:.word);tokenizer.string=text
        let ignored:Set<String>=["的","是","在","与","和","及","或","等","了","个","一个","什么","下列","请","of","the","a","and","to","is"]
        var counts=[String:Int]()
        tokenizer.enumerateTokens(in:text.startIndex..<text.endIndex){range,_ in let value=String(text[range]).trimmingCharacters(in:.whitespacesAndNewlines);if (2...24).contains(value.count),!ignored.contains(value.lowercased()){counts[value,default:0] += 1};return true}
        return counts.keys.sorted{let a=counts[$0,default:0]*$0.count,b=counts[$1,default:0]*$1.count;return a==b ? $0<$1:a>b}.prefix(6).map{String($0)}
    }
    func automatic(_ image:CGImage,store:Store?)async{guard !hold,!busy,lastSubmitted==nil else{return};do{let text=try await Task.detached(priority:.utility){let scale=min(1,1600/CGFloat(max(image.width,image.height)));let width=max(1,Int(CGFloat(image.width)*scale)),height=max(1,Int(CGFloat(image.height)*scale));guard let context=CGContext(data:nil,width:width,height:height,bitsPerComponent:8,bytesPerRow:0,space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue) else{return ""};context.draw(image,in:CGRect(x:0,y:0,width:width,height:height));guard let snapshot=context.makeImage() else{return ""};return try MobileNotebook.ocr(snapshot)}.value;guard !text.isEmpty,text != lastOCR,!hold else{return};lastOCR=text;query=Self.terms(text).joined(separator:" ");await lookup(query,store:store)}catch{status=error.localizedDescription}}
    private func lookup(_ text:String,store:Store?)async{guard let store else{status="请先导入MedCore教材数据";return};let terms=Self.terms(text);guard !terms.isEmpty else{status="请输入有效关键词";return};busy=true;defer{busy=false};do{let books=try await store.textbooks();var allPoints=[String:KnowledgePoint](),allQuestions=[String:Question](),linked=Set<String>()
        for term in terms{try Task.checkCancellation();for point in try await store.privateKnowledge(search:term){allPoints[point.id]=point};for book in books{if !book.hasPrefix("私人 · "){for var point in try await store.publicKnowledge(textbook:book,search:term){point.id=book+"/"+point.id;allPoints[point.id]=point}};for question in try await store.browse(textbook:book,search:term){allQuestions[question.id]=question}}}
        for point in allPoints.values.prefix(30){for reference in point.questionReferences.prefix(10){if let q=try await store.resolveQuestion(reference){allQuestions[q.id]=q;linked.insert(q.id)}}}
        func score(_ value:String)->Int{terms.reduce(0){$0+(value.localizedCaseInsensitiveContains($1) ? $1.count:0)}}
        points=Array(allPoints.values.sorted{score($0.title)*4+score($0.body)>score($1.title)*4+score($1.body)}.prefix(8))
        questions=Array(allQuestions.values.sorted{score($0.prompt)+score($0.knowledge)*3+(linked.contains($0.id) ? 100:0)>score($1.prompt)+score($1.knowledge)*3+(linked.contains($1.id) ? 100:0)}.prefix(12))
        status="\(points.count)个知识点 · \(questions.count)道配套题"
    }catch{status=error.localizedDescription}}
}
struct MobileLearningPanel:View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var camera:PhoneCamera
    @ObservedObject var stage:MobileStage
    @ObservedObject var library:MobileMedCore
    @ObservedObject var notes:MobileNotebook
    @StateObject private var learning=MobileLearning()
    @State private var expanded=false
    @State private var practice=false
    @State private var current=0
    @FocusState private var focused:Bool
    @AppStorage("classroom.autoKnowledge") private var automatic=true
    var body:some View{
        let _ = interfaceLocale
        VStack(alignment:.leading,spacing:6){HStack{Toggle("课堂知识联动",isOn:$automatic);Button(expanded ? L("收起"):L("展开")){expanded.toggle()}};HStack{TextField("关键词（回车搜索，再回车清空）",text:$learning.query).focused($focused).textFieldStyle(.roundedBorder).onSubmit{Task{await learning.submit(library.store);current=0}};Button("匹配"){Task{await learning.submit(library.store);current=0}}.disabled(learning.busy)};Text(L(learning.status)).font(.caption).foregroundStyle(.secondary)
        if expanded{Toggle("固定本组练习（暂停自动更新）",isOn:$learning.hold).font(.caption);ScrollView{VStack(alignment:.leading,spacing:10){ForEach(learning.points){point in DisclosureGroup(point.title){Text(point.body).textSelection(.enabled);Button("加入笔记"){notes.append(point.title+"\n"+point.body)};MobileAIExplanation(title:point.title,prompt:point.title+"\n"+point.body,notes:notes)}};if learning.questions.indices.contains(current){DisclosureGroup("配套练习",isExpanded:$practice){MobileQuestionCard(question:learning.questions[current],store:library.store,notes:notes,next:current+1<learning.questions.count ? {current += 1}:nil).id(learning.questions[current].id)}}}}.frame(maxHeight:280)}
    }.padding(8).background(.quaternary.opacity(0.4),in:RoundedRectangle(cornerRadius:10)).onChange(of:practice){_,value in if value{learning.hold=true}}.task{while !Task.isCancelled{try? await Task.sleep(for:.seconds(8));guard !Task.isCancelled else{return};if automatic,!focused,!camera.frozen,let image=stage.image?.cgImage{await learning.automatic(image,store:library.store)}}}}
}
