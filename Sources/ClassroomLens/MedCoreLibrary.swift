import SwiftUI
import CSQLite
import MedCoreCore

struct LibraryEntry: Identifiable, Sendable {
    let id: String
    let title: String
    let body: String
    let source: String
}
actor MedCoreReader {
    func search(folder: URL, knowledge: Bool, query: String) throws -> [LibraryEntry] {
        let main = folder.appendingPathComponent("private-v2.sqlite")
        guard FileManager.default.fileExists(atPath: main.path) else { throw NSError(domain: "MedCore", code: 1, userInfo: [NSLocalizedDescriptionKey:"未找到 MedCore 数据库，请选择 MedCore 数据目录。"] ) }
        var result: [LibraryEntry] = []
        func rows(_ url: URL, sql: String, bindings: [String]) throws -> [[String]] {
            var db: OpaquePointer?
            guard sqlite3_open_v2(url.path, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK else { if db != nil { sqlite3_close(db) }; throw CocoaError(.fileReadNoPermission) }
            defer { sqlite3_close(db) }; sqlite3_busy_timeout(db, 1500)
            var statement: OpaquePointer?
            guard sqlite3_prepare_v2(db, sql, -1, &statement, nil) == SQLITE_OK else { throw CocoaError(.fileReadCorruptFile) }
            defer { sqlite3_finalize(statement) }
            for (i,value) in bindings.enumerated() { _ = value.withCString { sqlite3_bind_text(statement, Int32(i+1), $0, -1, unsafeBitCast(-1, to: sqlite3_destructor_type.self)) } }
            var output: [[String]] = []
            var status = sqlite3_step(statement)
            while status == SQLITE_ROW {
                try Task.checkCancellation()
                output.append((0..<sqlite3_column_count(statement)).map { sqlite3_column_text(statement,$0).map { String(cString:$0) } ?? "" })
                status = sqlite3_step(statement)
            }
            guard status == SQLITE_DONE else { throw CocoaError(.fileReadUnknown) }; return output
        }
        let privateSQL = knowledge ? "SELECT id,title,body,textbook FROM private_knowledge WHERE deleted=0 AND instr(lower(title||' '||body),lower(?))>0 ORDER BY updated DESC,id" : "SELECT id,prompt,options||char(10)||'答案索引：'||answer||char(10)||explanation,textbook FROM private_questions WHERE instr(lower(prompt||' '||explanation),lower(?))>0 ORDER BY id"
        for row in try rows(main, sql: privateSQL, bindings: [query]) { result.append(LibraryEntry(id:"private/"+row[0],title:row[1],body:row[2],source:row[3]+" · 私人")) }
        let packages = try rows(main, sql:"SELECT filename,title,package_id FROM installed_packages UNION ALL SELECT filename,name,filename FROM packages ORDER BY 2,3", bindings: [])
        for package in packages {
            try Task.checkCancellation()
            guard package[0] == URL(fileURLWithPath:package[0]).lastPathComponent else { continue }
            let url = folder.appendingPathComponent(package[0])
            guard FileManager.default.fileExists(atPath: url.path) else { continue }
            if knowledge {
                let exists = try rows(url, sql: "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_points'", bindings: [])
                if exists.isEmpty { continue } // Older public question packs have no knowledge table.
            }
            let sql = knowledge ? "SELECT id,title,body,chapter FROM knowledge_points WHERE instr(lower(title||' '||body),lower(?))>0 ORDER BY id" : "SELECT id,prompt,options||char(10)||'答案索引：'||answer||char(10)||explanation,'' FROM questions WHERE instr(lower(prompt||' '||explanation),lower(?))>0 ORDER BY id"
            for row in try rows(url,sql:sql,bindings:[query]) { result.append(LibraryEntry(id:"public/"+package[2]+"/"+row[0],title:row[1],body:row[2],source:package[1]+" "+row[3])) }
        }
        return result
    }
}
@MainActor private func openMedCore() {
    if let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "app.medcore.mac") {
        NSWorkspace.shared.openApplication(at: url, configuration: .init()) { _, error in
            if let error { DispatchQueue.main.async { NSApp.presentError(error) } }
        }
    } else {
        let alert = NSAlert()
        alert.messageText = L("未找到 MedCore 应用")
        alert.runModal()
    }
}

struct MedCoreLibrary: View {
    @Environment(\.locale) private var interfaceLocale
    let knowledge: Bool
    var insert: (String) -> Void
    @State private var query = ""
    @FocusState private var searchFocused:Bool
    @State private var rows: [LibraryEntry] = []
    @State private var status = ""
    @State private var refresh = UUID()
    @AppStorage("medcore.library.directory") private var folderPath = ""
    private let reader = MedCoreReader()
    private var request: MedCoreLibraryRequest {
        MedCoreLibraryRequest(directory: folderPath, query: query, refresh: refresh)
    }
    var body: some View {
        let _ = interfaceLocale
        
        if !knowledge {MedCorePracticeLibrary(insert:insert)}else{libraryBody}
    }
    private var libraryBody:some View {
        VStack(alignment: .leading) {
            HStack { TextField("搜索知识点", text:$query).textFieldStyle(.roundedBorder).focused($searchFocused); Button("刷新") { refresh = UUID() } }
            HStack {
                Button("选择数据目录") { let panel = NSOpenPanel(); panel.canChooseFiles = false; panel.canChooseDirectories = true; if panel.runModal() == .OK, let url = panel.url { folderPath = url.path; refresh = UUID() } }
                Button("打开 MedCore") { openMedCore() }
            }
            Text(L(status)).font(.caption).foregroundStyle(.secondary)
            ScrollView {LazyVStack(alignment:.leading,spacing:12){ForEach(rows) { row in
                DisclosureGroup {
                    Text(row.body).textSelection(.enabled)
                    AirDropButton(title:"投送知识点"){AirDropTransfer.encoded([MedCoreCore.KnowledgePoint(title:row.title,body:row.body,textbook:row.source,origin:"imported")],name:"MedCore知识点")}
                    AIExplanation(input:.knowledge(id:row.id,title:row.title,body:row.body,source:row.source),insert:insert)
                    Button("加入课堂笔记") { insert(row.title+"\n"+row.body+"\n来源："+row.source) }
                } label: { VStack(alignment:.leading) { Text(row.title).lineLimit(3); Text(row.source).font(.caption).foregroundStyle(.secondary) } }.padding(10).background(.quaternary.opacity(0.3),in:RoundedRectangle(cornerRadius:10)).contextMenu{Button("复制知识点"){NSPasteboard.general.clearContents();NSPasteboard.general.setString(row.title+"\n"+row.body+"\n来源："+row.source,forType:.string)}}
            }}}
        }.onReceive(NotificationCenter.default.publisher(for:.classroomFind)){_ in if NSApp.keyWindow?.sheetParent==nil{searchFocused=true}}.onChange(of: folderPath) { _, _ in rows = [] }
        .task(id: request) {
            let search = request
            await search.observe { folder, live in
                let result = try await reader.search(folder: folder, knowledge: true, query: search.query)
                try Task.checkCancellation()
                rows = live ? liveLibraryRows(result, previous: rows) : result
                status = "MedCore 自动同步 · \(result.count) 个知识点"
            } onError: { status = $0.localizedDescription }
        }
    }
}

struct MedCorePracticeLibrary:View {
    @Environment(\.locale) private var interfaceLocale
    let insert:(String)->Void
    @State private var activeQuestionID:String?
    @State private var query=""
    @FocusState private var searchFocused:Bool
    @State private var rows:[MedCoreCore.Question]=[]
    @State private var status=""
    @State private var refresh=UUID()
    @AppStorage("medcore.library.directory") private var directory=""
    private let bridge = ClassroomMedCore.shared
    private var request: MedCoreLibraryRequest {
        MedCoreLibraryRequest(directory: directory, query: query, refresh: refresh)
    }
    var body:some View {
        let _ = interfaceLocale
        
        VStack(alignment:.leading,spacing:10){
            HStack{TextField("搜索题目",text:$query).textFieldStyle(.roundedBorder).focused($searchFocused).onSubmit{refresh=UUID()};Button("刷新"){refresh=UUID()};Menu("题库选项"){Button("选择数据目录"){let panel=NSOpenPanel();panel.canChooseFiles=false;panel.canChooseDirectories=true;if panel.runModal() == .OK,let url=panel.url{directory=url.path;refresh=UUID()}};Button("打开 MedCore"){openMedCore()}}.fixedSize()}
            Text(L(status)).font(.caption).foregroundStyle(.secondary)
            ScrollViewReader { proxy in
                ScrollView{LazyVStack(alignment:.leading,spacing:7){ForEach(Array(rows.enumerated()),id:\.element.id){index,question in
                    let nextID = index + 1 < rows.count ? rows[index + 1].id : nil
                    ClassroomQuestion(question:question,bridge:bridge,insert:insert,expanded:Binding(get:{activeQuestionID==question.id},set:{value in if value{activeQuestionID=question.id}else if activeQuestionID==question.id{activeQuestionID=nil}}),next:nextID.map { id in { activeQuestionID = id } })
                        .id(ClassroomAnswerDefinition(question))
                        .padding(10).background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius:8)).id(question.id)
                }}}
                .onChange(of:activeQuestionID){_,id in if let id {withAnimation{proxy.scrollTo(id,anchor:.top)}}}
            }
            Text("选择答案后回车提交 · 再按回车进入下一题").font(.caption).foregroundStyle(.secondary)
        }.onReceive(NotificationCenter.default.publisher(for:.classroomFind)){_ in if NSApp.keyWindow?.sheetParent==nil{searchFocused=true}}.onChange(of: directory) { _, _ in rows = []; activeQuestionID = nil }
        .task(id: request) {
            let search = request
            await search.observe { folder, live in
                let values = try await bridge.questions(query: search.query, folder: folder)
                try Task.checkCancellation()
                if let activeQuestionID, !values.contains(where: { $0.id == activeQuestionID }) {
                    self.activeQuestionID = nil
                }
                rows = live ? liveLibraryRows(values, previous: rows, answering: activeQuestionID != nil) : values
                status = "MedCore 自动同步 · \(values.count) 道题 · 作答后可查看 AI 讲解"
            } onError: { status = $0.localizedDescription }
        }
    }
}
