import SwiftUI
import AppKit

struct LocalApplication: Identifiable, Sendable {
    let id: String
    let name: String
    let url: URL
    let category: String
}
struct ApplicationPreference: Codable {
    var pinned: Bool?
    var hidden = false
    var category: String?
    var opens = 0
    var lastOpened: Date?
}
@MainActor final class ApplicationCatalog: ObservableObject {
    @Published var applications: [LocalApplication] = []
    @Published var preferences: [String:ApplicationPreference] = [:]
    @Published var order: [String] = []
    @Published var status = "正在读取本机应用"
    private let defaults:UserDefaults
    private let key = "classroom.application.preferences.v1"
    private let orderKey = "classroom.application.order.v1"
    init(defaults:UserDefaults = .standard) {
        self.defaults = defaults
        if let data = defaults.data(forKey:key), let values = try? JSONDecoder().decode([String:ApplicationPreference].self,from:data) { preferences = values }
        order = defaults.stringArray(forKey:orderKey) ?? []
    }
    nonisolated static func classify(_ name:String, id:String) -> String {
        let value = (name+" "+id).lowercased()
        if name.lowercased() == "qq" { return "通讯" }
        let sets: [(String,[String])] = [
            ("AI",["chatgpt","openai.codex","claude","anthropic","deepseek","grok","gemini","copilot","perplexity","poe","ollama","lm studio","jan.ai","msty","cherry studio","豆包","通义","千问","kimi","智谱","文心","腾讯元宝","纳米ai","cursor","windsurf","trae","qwen"]),
            ("笔记",["notes","notion","obsidian","onenote","evernote","bear.","logseq","joplin","goodnotes","notability","simplenote","craft","anytype","思源","有道云笔记","印象笔记","备忘录","无边记","freeform","pages","wps","microsoft.word","google docs","飞书文档"]),
            ("通讯",["wechat","微信","com.tencent.qq","wecom","dingtalk","钉钉","飞书","lark","slack","teams","telegram","signal","whatsapp","discord","messages","ichat","facetime","mail","outlook","gmail","zoom","tencentmeeting","学习通","xiqueer","喜鹊儿"])
        ]
        return sets.first(where:{ _,keywords in keywords.contains(where:{value.contains($0)}) })?.0 ?? "其他"
    }
    func scan() {
        status = "正在扫描已安装应用…"
        Task {
            let values = await Task.detached(priority:.utility) { Self.installedApps() }.value
            var combined=values
            for path in defaults.stringArray(forKey:"classroom.application.customPaths.v1") ?? [] {
                let url=URL(fileURLWithPath:path)
                guard FileManager.default.fileExists(atPath:path),let bundle=Bundle(url:url) else { continue }
                let id=bundle.bundleIdentifier ?? path
                if !combined.contains(where:{$0.id==id}) { let name=bundle.object(forInfoDictionaryKey:"CFBundleDisplayName") as? String ?? url.deletingPathExtension().lastPathComponent;combined.append(LocalApplication(id:id,name:name,url:url,category:Self.classify(name,id:id))) }
            }
            applications = combined; status = "已识别 \(combined.count) 个本机应用；推荐依据仅为本应用内打开记录"
        }
    }
    nonisolated static func installedApps() -> [LocalApplication] {
                let roots = [URL(fileURLWithPath:"/Applications"),FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Applications"),URL(fileURLWithPath:"/System/Applications")]
                var found: [String:LocalApplication] = [:]
                for root in roots {
                    guard let enumeration = FileManager.default.enumerator(at:root,includingPropertiesForKeys:[.isDirectoryKey],options:[.skipsHiddenFiles]) else { continue }
                    for case let url as URL in enumeration {
                        if url.pathExtension.lowercased() == "app" {
                            enumeration.skipDescendants()
                            let metadata = NSDictionary(contentsOf:url.appendingPathComponent("Contents/Info.plist")) as? [String:Any] ?? [:]
                            let id = metadata["CFBundleIdentifier"] as? String ?? url.path
                            let name = metadata["CFBundleDisplayName"] as? String ?? metadata["CFBundleName"] as? String ?? url.deletingPathExtension().lastPathComponent
                            if found[id] == nil { found[id] = LocalApplication(id:id,name:name,url:url,category:Self.classify(name,id:id)) }
                        }
                    }
                }
                return found.values.sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
    }
    func addApplication() {
        let panel=NSOpenPanel();panel.allowedContentTypes=[.application];panel.directoryURL=URL(fileURLWithPath:"/Applications")
        guard panel.runModal() == .OK,let url=panel.url,let bundle=Bundle(url:url) else { return }
        var paths=defaults.stringArray(forKey:"classroom.application.customPaths.v1") ?? []
        if !paths.contains(url.path) { paths.append(url.path);defaults.set(paths,forKey:"classroom.application.customPaths.v1") }
        let id=bundle.bundleIdentifier ?? url.path
        let app=LocalApplication(id:id,name:bundle.object(forInfoDictionaryKey:"CFBundleDisplayName") as? String ?? url.deletingPathExtension().lastPathComponent,url:url,category:Self.classify(url.lastPathComponent,id:id))
        if !applications.contains(where:{$0.id==id}) { applications.append(app) }
        update(app) { $0.pinned=true;$0.hidden=false }
    }
    func preference(_ app:LocalApplication)->ApplicationPreference { preferences[app.id] ?? ApplicationPreference() }
    func category(_ app:LocalApplication)->String { preference(app).category ?? app.category }
    func isPinned(_ app:LocalApplication)->Bool { preference(app).pinned ?? (category(app) != "其他") }
    var pinned: [LocalApplication] {
        applications.filter { isPinned($0) && !preference($0).hidden }.sorted {
            let a = order.firstIndex(of:$0.id) ?? Int.max, b = order.firstIndex(of:$1.id) ?? Int.max
            return a == b ? $0.name.localizedStandardCompare($1.name) == .orderedAscending : a < b
        }
    }
    var recommended: [LocalApplication] {
        Array(applications.filter { !isPinned($0) && !preference($0).hidden }.sorted {
            let a=preference($0),b=preference($1)
            if a.opens != b.opens { return a.opens > b.opens }
            if a.lastOpened != b.lastOpened { return (a.lastOpened ?? .distantPast) > (b.lastOpened ?? .distantPast) }
            return $0.name.localizedStandardCompare($1.name) == .orderedAscending
        }.prefix(12))
    }
    func update(_ app:LocalApplication,_ change:(inout ApplicationPreference)->Void) {
        var value=preference(app);change(&value);preferences[app.id]=value;persist()
    }
    func move(_ app:LocalApplication,by delta:Int) {
        var ids=pinned.map(\.id)
        guard let index=ids.firstIndex(of:app.id),ids.indices.contains(index+delta) else { return }
        ids.swapAt(index,index+delta);order=ids;persist()
    }
    func persist() {
        do { defaults.set(try JSONEncoder().encode(preferences),forKey:key);defaults.set(order,forKey:orderKey) }
        catch { status=error.localizedDescription }
    }
    func open(_ app:LocalApplication) {
        NSWorkspace.shared.openApplication(at:app.url,configuration:.init()) { _,error in
            Task { @MainActor in
                if let error { self.status=error.localizedDescription }
                else { self.update(app) { $0.opens += 1; $0.lastOpened=Date() };self.status="已打开："+app.name }
            }
        }
    }
}
struct ApplicationHub:View {
    @Environment(\.locale) private var interfaceLocale
    var importFiles:()->Void
    @StateObject private var catalog=ApplicationCatalog()
    @State private var query=""
    @State private var showAll=false
    private func row(_ app:LocalApplication,reorder:Bool=false)->some View {
        HStack {
            Image(nsImage:NSWorkspace.shared.icon(forFile:app.url.path)).resizable().frame(width:24,height:24)
            Button { catalog.open(app) } label: { VStack(alignment:.leading) { Text(app.name);Text(LocalizedStringKey(catalog.category(app))).font(.caption).foregroundStyle(.secondary) } }.buttonStyle(.plain)
            Spacer()
            if reorder { Button("↑") { catalog.move(app,by:-1) };Button("↓") { catalog.move(app,by:1) } }
            Menu {
                Button(LocalizedStringKey(catalog.isPinned(app) ? "取消固定" : "固定推荐")) { catalog.update(app) { $0.pinned = !catalog.isPinned(app);$0.hidden=false } }
                Button("隐藏此推荐") { catalog.update(app) { $0.hidden=true } }
                if catalog.preference(app).hidden { Button("恢复推荐") { catalog.update(app) { $0.hidden=false } } }
                Menu("设定分类") { ForEach(["AI","笔记","通讯","其他"],id:\.self) { kind in Button(kind) { catalog.update(app) { $0.category=kind } } } }
            } label: { Image(systemName:"ellipsis.circle") }.menuStyle(.borderlessButton).frame(width:28)
        }.padding(.vertical,3)
    }
    var body:some View {
        let _ = interfaceLocale
        
        VStack(alignment:.leading,spacing:10) {
            HStack { TextField("搜索本机应用",text:$query).textFieldStyle(.roundedBorder);Button("刷新") { catalog.scan() };Button("添加应用…") { catalog.addApplication() } }
            Text(L(catalog.status)).font(.caption).foregroundStyle(.secondary)
            List {
                if query.isEmpty {
                    Section("固定推荐 · 可排序、取消固定或隐藏") { ForEach(catalog.pinned) { row($0,reorder:true) } }
                    Section("常用推荐") { ForEach(catalog.recommended) { row($0) } }
                }
                Section("全部应用 · 包括已隐藏应用") {
                    Toggle("展开全部已安装应用",isOn:$showAll)
                    if showAll || !query.isEmpty { ForEach(catalog.applications.filter { query.isEmpty || $0.name.localizedStandardContains(query) || $0.id.localizedStandardContains(query) }) { row($0) } }
                }
                Section("网页与系统文件") {
                    Link("Google Drive",destination:URL(string:"https://drive.google.com")!)
                    Link("Google Docs",destination:URL(string:"https://docs.google.com")!)
                    Link("Gmail",destination:URL(string:"https://mail.google.com")!)
                    Button("浏览器") { if let app=NSWorkspace.shared.urlForApplication(toOpen:URL(string:"https://example.com")!) { NSWorkspace.shared.openApplication(at:app,configuration:.init()) } }
                    Button("访达 / Macintosh HD") { NSWorkspace.shared.open(URL(fileURLWithPath:"/")) }
                    Button("导入文件到笔记",action:importFiles)
                    Button("废纸篓") { NSWorkspace.shared.open(FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".Trash")) }
                }
            }
            Text("AI/笔记/通讯分类采用名称识别，可手动修正；取消推荐不会卸载应用。系统分享仍在笔记页。").font(.caption).foregroundStyle(.secondary)
        }.task { catalog.scan() }

    }
}
