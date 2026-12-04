import SwiftUI
import NaturalLanguage
import MedCoreCore

// Reusing a publisher's item ID after an edit must not carry a draft answer into a different question.
struct ClassroomAnswerDefinition: Hashable {
    let prompt: String
    let kind: String
    let options: [String]
    let answer: Int
    let indices: [Int]?
    let referenceAnswer: String?
    let scoringPoints: [String]?

    init(_ question: Question) {
        prompt = question.prompt
        kind = question.kind
        options = question.options
        answer = question.answer
        indices = question.answerIndices
        referenceAnswer = question.answerText ?? (["单选", "多选", "判断"].contains(kind) ? nil : question.explanation)
        scoringPoints = question.scoringPoints
    }
}

struct LearningMatches { var knowledge:[KnowledgePoint]=[];var questions:[Question]=[] }
actor ClassroomMedCore {
    static let shared = ClassroomMedCore()
    static func directory(selectedPath: String = UserDefaults.standard.string(forKey: "medcore.library.directory") ?? "") -> URL {
        if !selectedPath.isEmpty { return URL(fileURLWithPath: selectedPath, isDirectory: true) }
        let home=FileManager.default.homeDirectoryForCurrentUser
        let sandbox=home.appendingPathComponent("Library/Containers/app.medcore.mac/Data/Library/Application Support/MedCore")
        return FileManager.default.fileExists(atPath:sandbox.appendingPathComponent("private-v2.sqlite").path) ? sandbox : home.appendingPathComponent("Library/Application Support/MedCore")
    }
    private let overrideDirectory:URL?
    init(directory:URL?=nil){overrideDirectory=directory}
    private var store:Store?
    private var openedFile: MedCoreDatabaseFile?
    private var path=""
    func database(in folder: URL? = nil)throws->Store {
        let url=folder ?? overrideDirectory ?? Self.directory()
        let file = try MedCoreDatabaseFile(folder: url)
        if let store, path == url.path, file == openedFile { return store }
        let current = try Store(directory: url)
        store = current
        path = url.path
        openedFile = file
        return current
    }
    func importNotes(_ text: String) async throws -> (added: Int, total: Int) {
        let db = try database()
        let points = try KnowledgeExchange.decode(Data(text.utf8), format: "txt")
        let added = try await db.importKnowledge(points)
        return (added, points.count)
    }

    func find(_ terms:[String])async throws->LearningMatches {
        let db=try database();let books=try await db.textbooks()
        var points:[String:KnowledgePoint]=[:];var questions:[String:Question]=[:]
        for term in terms.prefix(6) {
            try Task.checkCancellation()
            for point in try await db.privateKnowledge(search:term){points[point.id]=point}
            for book in books {
                try Task.checkCancellation()
                if !book.hasPrefix("私人 · ") {for var point in try await db.publicKnowledge(textbook:book,search:term){point.id="public/"+AIRequestGate.digest(book)+"/"+point.id;points[point.id]=point}}
                for question in try await db.browse(textbook:book,search:term) {questions[question.id]=question}
            }
        }
        func relevance(_ text: String) -> Int {
            terms.reduce(0) { $0 + (text.localizedCaseInsensitiveContains($1) ? $1.count : 0) }
        }
        var scored: [(KnowledgePoint, Int)] = points.values.map { point in
            let score = relevance(point.title) * 4 + relevance(point.chapter) * 2 + relevance(point.body)
            return (point, score)
        }
        scored.sort { lhs, rhs in
            if lhs.1 != rhs.1 { return lhs.1 > rhs.1 }; return lhs.0.id < rhs.0.id
        }
        var visible: [KnowledgePoint] = []
        var positions: [[String]: Int] = [:]
        for (point, _) in scored {
            let content = [point.title, point.body, point.textbook, point.chapter, point.editionID ?? ""]
                .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            if let position = positions[content] {
                visible[position].questionReferences += point.questionReferences
            } else if visible.count < 8 {
                positions[content] = visible.count
                visible.append(point)
            }
        }

        var linkedRank: [String: Int] = [:]
        var visited = Set<String>()
        for (rank, point) in visible.enumerated() {
            var found = 0
            for reference in point.questionReferences {
                try Task.checkCancellation()
                guard visited.insert(reference).inserted else { continue }
                let question: Question?
                if let existing = questions[reference] { question = existing }
                else { question = try await db.resolveQuestion(reference) }
                if let question {
                    linkedRank[question.id] = min(linkedRank[question.id] ?? rank, rank)
                    questions[question.id] = question
                    found += 1
                    if found == 12 { break }
                }
            }
            if linkedRank.count >= 12 { break }
        }
        let practice = questions.values.map { question in
            (question, linkedRank[question.id] ?? Int.max, relevance(question.prompt) + 3 * relevance(question.knowledge))
        }.sorted { lhs, rhs in
            if lhs.1 != rhs.1 { return lhs.1 < rhs.1 }
            if lhs.2 != rhs.2 { return lhs.2 > rhs.2 }
            return lhs.0.id < rhs.0.id
        }
        return LearningMatches(knowledge: visible, questions: practice.prefix(12).map { $0.0 })
    }
    func questions(query: String, folder: URL? = nil) async throws -> [Question] {
        let db = try database(in: folder)
        var rows: [Question] = []
        for book in try await db.textbooks() {
            var cursor: Int64 = 0
            repeat {
                try Task.checkCancellation()
                let page = try await db.browse(textbook: book, after: cursor, search: query)
                guard let last = page.last else { break }
                rows.append(contentsOf: page)
                cursor = last.localID
            } while true
        }
        return rows
    }
    func answer(_ q:Question,selected:Set<Int>,text:String,selfReviewed:Bool?,elapsed:Double)async throws->Bool {
        let db=try database()
        guard let current=try await db.resolveQuestion(q.id),ClassroomAnswerDefinition(current) == ClassroomAnswerDefinition(q) else{throw NoteError(text:"MedCore题目已变更，请重新识别后答题")}
        let correct:Bool
        if current.kind=="单选" {guard let choice=selected.first,selected.count==1 else{throw NoteError(text:"请选择一个答案")};try await db.recordAnswer(current,choice:choice,elapsed:elapsed);correct=choice==current.answer}
        else {correct=try await db.recordStructuredAnswer(current,selected:Array(selected),text:text,selfReviewed:selfReviewed,elapsed:elapsed);if !correct && !["多选","判断"].contains(current.kind){try await db.addMistake(current.id)}}
        DistributedNotificationCenter.default().postNotificationName(Notification.Name("MedCore.classroom.updated"),object:nil,userInfo:nil,deliverImmediately:true)
        return correct
    }
    static func keywords(_ text:String, manual: Bool = false)->[String] {
        let tokenizer=NLTokenizer(unit:.word);tokenizer.string=String(text.prefix(12000));let source=tokenizer.string!
        let stop:Set<String>=["这个","那个","我们","你们","就是","可以","一个","什么","所以","因为","下面","上面","以及","the","and","with","that","from"]
        var counts:[String:Int]=[:]
        tokenizer.enumerateTokens(in:source.startIndex..<source.endIndex){range,_ in let word=String(source[range]).trimmingCharacters(in:.punctuationCharacters).lowercased();if word.count>=2 && word.count<=24 && !stop.contains(word) && word.unicodeScalars.contains(where:CharacterSet.letters.contains){counts[word,default:0]+=1};return true}
        let ranked = counts.keys.sorted{let a=counts[$0]!*2+min(6,$0.count),b=counts[$1]!*2+min(6,$1.count);return a==b ? $0<$1:a>b}
        let phrase = text.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if manual, (1...40).contains(phrase.count), !phrase.contains(where: \.isNewline),
           phrase.unicodeScalars.contains(where: CharacterSet.letters.contains) {
            return [phrase] + ranked.filter { $0 != phrase }.prefix(5)
        }
        return Array(ranked.prefix(6))
    }
}
struct ClassroomLearningPanel:View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var camera:Camera
    let insert:(String)->Void
    @AppStorage("classroom.autoKnowledge") private var enabled=true
    @Binding var expanded: Bool
    @State private var holdResults=false
    @State private var matches=LearningMatches()
    @State private var terms:[String]=[]
    @State private var manual=""
    @State private var lastSubmitted:String?
    @FocusState private var keywordFocused:Bool
    @State private var status="识别黑板关键词，匹配本机 MedCore 教材与题库"
    @State private var lastAutomaticQuery = ""
    @State private var requestID = UUID()
    @State private var manualTask: Task<Void, Never>?
    @State private var activeQuestionID: String?
    private let bridge = ClassroomMedCore.shared
    private var acceptsAutomaticResults: Bool {
        enabled && !holdResults && !keywordFocused && lastSubmitted == nil &&
        (manual.isEmpty || manual == lastAutomaticQuery)
    }
    var body:some View {
        let _ = interfaceLocale
        
        VStack(alignment:.leading,spacing:6){
            HStack{Toggle("自动匹配黑板内容",isOn:$enabled);Spacer();Button(expanded ? L("收起结果"):L("展开结果")){expanded.toggle()}}
            if enabled || expanded {
                HStack{TextField("输入知识点或关键词",text:$manual).textFieldStyle(.roundedBorder).focused($keywordFocused).onSubmit{submit(clearRepeated:true)};Button("搜索"){submit(clearRepeated:false)}.disabled(manual.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)}
                Text(L(status)).font(.caption).foregroundStyle(.secondary).lineLimit(2)
            }
            if expanded {
                Toggle("锁定本组结果",isOn:$holdResults).font(.caption).help("做题时暂停自动替换知识点和配套题")
                ScrollView {VStack(alignment:.leading,spacing:12){
                    ForEach(matches.knowledge){point in DisclosureGroup(point.title){Text(point.body).textSelection(.enabled);Text(point.textbook).font(.caption);Button("加入笔记"){insert(point.title+"\n"+point.body)};AIExplanation(input:.knowledge(id:point.id,title:point.title,body:point.body,source:point.textbook),insert:insert)}}
                    ForEach(Array(matches.questions.enumerated()), id: \.element.id) { index, question in
                        ClassroomQuestion(question: question, bridge: bridge, insert: insert, expanded: Binding(
                            get: { activeQuestionID == question.id },
                            set: { open in
                                if open { holdResults = true; activeQuestionID = question.id }
                                else if activeQuestionID == question.id { activeQuestionID = nil }
                            }), next: index + 1 < matches.questions.count ? {
                                activeQuestionID = matches.questions[index + 1].id
                            } : nil)
                    }
                }}.frame(maxHeight:.infinity)
            }
        }.padding(10).background(.quaternary.opacity(0.3),in:RoundedRectangle(cornerRadius:10))
        .task(id: camera.slot) {
            var previousText = ""
            while !Task.isCancelled {
                do {
                    try await Task.sleep(for: .seconds(5))
                    guard acceptsAutomaticResults,
                          let image = camera.frame?.cgImage(forProposedRect: nil, context: nil, hints: nil)
                    else { continue }
                    let generation = requestID
                    let text = try await Task.detached(priority: .utility) { try NoteCodec.ocr(image) }.value
                    try Task.checkCancellation()
                    guard generation == requestID, acceptsAutomaticResults, !text.isEmpty,
                          text != previousText else { continue }
                    let keys = ClassroomMedCore.keywords(text)
                    guard !keys.isEmpty, terms != keys else { continue }
                    if await match(keys, generation: generation, automatic: true) { previousText = text }
                } catch is CancellationError { return }
                catch { if acceptsAutomaticResults { status = error.localizedDescription } }
            }
        }
        .onDisappear { manualTask?.cancel() }
    }

    private func submit(clearRepeated: Bool) {
        manualTask?.cancel()
        let generation = UUID()
        requestID = generation
        if clearRepeated, lastSubmitted == manual {
            manual = ""; lastSubmitted = nil; lastAutomaticQuery = ""; terms = []; matches = LearningMatches()
            activeQuestionID = nil; status = "已清空，请输入新关键词"; keywordFocused = true
            return
        }
        guard !manual.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        lastSubmitted = manual
        let keys = ClassroomMedCore.keywords(manual, manual: true)
        guard !keys.isEmpty else { status = "未识别到有效关键词"; return }
        status = "正在匹配：" + manual
        manualTask = Task { _ = await match(keys, generation: generation, automatic: false) }
    }

    @MainActor private func match(_ keys: [String], generation: UUID, automatic: Bool) async -> Bool {
        do {
            let result = try await bridge.find(keys)
            try Task.checkCancellation()
            guard generation == requestID, !automatic || acceptsAutomaticResults else { return false }
            terms = keys
            if automatic { lastAutomaticQuery = keys.joined(separator: " "); manual = lastAutomaticQuery }
            if let activeQuestionID, !result.questions.contains(where: { $0.id == activeQuestionID }) {
                self.activeQuestionID = nil
            }
            matches = result
            if result.knowledge.isEmpty && result.questions.isEmpty {
                status = "未找到相关知识点或题目，可换个关键词再搜"
            } else {
                status = "\(result.knowledge.count)个知识点 · \(result.questions.count)道配套题"
                expanded = true
            }
            return true
        } catch is CancellationError { return false }
        catch {
            if generation == requestID, !automatic || acceptsAutomaticResults { status = error.localizedDescription }
            return false
        }
    }
}
struct ClassroomQuestion:View {
    @Environment(\.locale) private var interfaceLocale
    let question:Question
    let bridge:ClassroomMedCore
    var insert:(String)->Void = {_ in}
    var expanded:Binding<Bool>?=nil
    var next:(()->Void)?=nil
    @State private var localExpanded=false
    @FocusState private var focusedOption: Int?
    @State private var interaction = 0
    @State private var selected:Set<Int>=[]
    @State private var response=""
    @State private var result:Bool?
    @State private var status=""
    @State private var saving=false
    @State private var started=Date()
    private var objective:Bool{["单选","多选","判断"].contains(question.kind)}
    var body:some View {
        let _ = interfaceLocale
        
        let isExpanded = expanded ?? $localExpanded
        DisclosureGroup(isExpanded: isExpanded) {
            VStack(alignment: .leading, spacing: 9) {
                Text(question.textbook + " · " + L(question.kind))
                    .font(.caption).foregroundStyle(.secondary)
                ForEach(question.options.indices, id: \.self) { index in
                    Toggle(question.options[index], isOn: Binding(get: { selected.contains(index) }, set: { value in
                        if question.kind == "单选" || question.kind == "判断" {
                            selected = value ? [index] : []
                        } else if value {
                            selected.insert(index)
                        } else {
                            selected.remove(index)
                        }
                        focusedOption = index
                        interaction += 1
                    }))
                    .focused($focusedOption, equals: index)
                    .disabled(result != nil || saving)
                }
                if objective {
                    Button("提交并同步 MedCore") { submit(nil) }
                        .disabled(selected.isEmpty || result != nil || saving)
                } else {
                    StudyTextEditor(text: $response).frame(height: 70)
                    if !response.isEmpty {
                        Text(question.answerText ?? question.explanation).textSelection(.enabled)
                        HStack {
                            Button("自评正确") { submit(true) }
                            Button("自评错误") { submit(false) }
                        }.disabled(result != nil || saving)
                    }
                }
                AirDropButton(title: "投送题目") {
                    AirDropTransfer.encoded([MedCoreCore.ExchangeQuestion(question: question)], name: "MedCore题目")
                }.controlSize(.small)
                if let correct = result {
                    Label(correct ? L("回答正确，已同步答题记录") : L("已加入 MedCore 错题本"),
                          systemImage: correct ? "checkmark.circle" : "xmark.circle")
                        .foregroundStyle(correct ? .green : .orange)
                    Text(question.explanation).textSelection(.enabled)
                    AIExplanation(input: .question(question, selected: selected, response: response), insert: insert)
                    if let next { Button("下一题 ↵", action: next) }
                }
                if !status.isEmpty { Text(L(status)).font(.caption) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.top, 5)
        } label: {
            Text(question.prompt)
                .fontWeight(isExpanded.wrappedValue ? .medium : .regular)
                .lineLimit(isExpanded.wrappedValue ? nil : 2)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .background(QuestionReturnKey(enabled: isExpanded.wrappedValue, interaction: interaction) {
            if saving{return true}
            if result != nil {guard let next else{return false};next();return true}
            guard objective,!selected.isEmpty else{return false}
            submit(nil);return true
        })
        .contextMenu{Button("复制题目与选项"){NSPasteboard.general.clearContents();NSPasteboard.general.setString(question.prompt+"\n"+question.options.enumerated().map{"\($0.offset+1). \($0.element)"}.joined(separator:"\n"),forType:.string)};if result != nil{Button("复制参考解析"){NSPasteboard.general.clearContents();NSPasteboard.general.setString(question.explanation,forType:.string)}}}
    }
    private func submit(_ grade:Bool?){guard !saving,result==nil else{return};interaction += 1;saving=true;Task{do{result=try await bridge.answer(question,selected:selected,text:response,selfReviewed:grade,elapsed:Date().timeIntervalSince(started));status=""}catch{status=error.localizedDescription};saving=false}}
}
