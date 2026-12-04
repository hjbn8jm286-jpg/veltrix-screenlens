import MedCoreCore
import SwiftUI
import AppKit
import UniformTypeIdentifiers

struct ImportedNoteDraft:Identifiable{let id=UUID();let name:String;var text:String;var included=true}

@MainActor final class Notebook: ObservableObject {
    @Published var text = ""
    @Published var status = "笔记自动保存在本机"
    @Published var importID = UUID()
    @Published var illustrations:[URL]=[]
    @Published var busy = false
    @Published var pending:[ImportedNoteDraft]=[]
    @Published var showPreview=false
    private var importTask:Task<Void,Never>?
    private var clipboardFiles:Set<URL>=[]
    func cancelImport(){importTask?.cancel()}
    func commitPreview(){for draft in pending where draft.included{append("【"+draft.name+"】\n"+draft.text)};pending=[];showPreview=false;status="已合并选中内容并保存"}
    func discardPreview(){pending=[];showPreview=false;status="已取消预览，原笔记保持不变"}
    private let file: URL
    private var illustrationManifest:URL{file.deletingPathExtension().appendingPathExtension("images.json")}
    func addIllustration(_ image:NSImage?){
        guard let image,let cg=image.cgImage(forProposedRect:nil,context:nil,hints:nil) else{status="当前没有批注画面";return}
        let url=file.deletingLastPathComponent().appendingPathComponent("批注-"+UUID().uuidString+".png")
        do{let data=NSBitmapImageRep(cgImage:cg).representation(using:.png,properties:[:]);guard let data else{return};try data.write(to:url,options:.atomic);illustrations.append(url);try JSONEncoder().encode(illustrations.map(\.lastPathComponent)).write(to:illustrationManifest,options:.atomic);status="已保存当前批注快照，图片导出时一并包含"}catch{status=error.localizedDescription}
    }
    func exportImages(_ format:String){
        let panel=NSOpenPanel();panel.canChooseDirectories=true;panel.canChooseFiles=false;panel.canCreateDirectories=true;panel.prompt="选择图片保存位置"
        guard panel.runModal() == .OK,let parent=panel.url else{return}
        let folder=parent.appendingPathComponent("课堂笔记图片-"+String(UUID().uuidString.prefix(8)))
        do{try FileManager.default.createDirectory(at:folder,withIntermediateDirectories:false);let images=illustrations.compactMap{NSImage(contentsOf:$0)?.cgImage(forProposedRect:nil,context:nil,hints:nil)};let files=try NoteImageExporter.write(text:text,illustrations:images,folder:folder,format:format);status="已导出\(files.count)张笔记图片（含已保存批注快照）";NSWorkspace.shared.open(folder)}catch{status=error.localizedDescription}
    }
    init(slot:Int=1) {
        let folder = FileManager.default.urls(for:.applicationSupportDirectory,in:.userDomainMask)[0].appendingPathComponent("ClassroomLens")
        file = folder.appendingPathComponent(slot==1 ? "ClassroomNotes.txt" : "ClassroomNotes-2.txt")
        do { try FileManager.default.createDirectory(at:folder,withIntermediateDirectories:true); if FileManager.default.fileExists(atPath:file.path) { text = try String(contentsOf:file,encoding:.utf8) } }
        catch { status = error.localizedDescription }
        if let data=try? Data(contentsOf:illustrationManifest),let names=try? JSONDecoder().decode([String].self,from:data){illustrations=names.filter{$0==URL(fileURLWithPath:$0).lastPathComponent}.map{file.deletingLastPathComponent().appendingPathComponent($0)}}
    }
    func save() { do { try Data(text.utf8).write(to:file,options:.atomic); status = "已自动保存 · \(text.count)字" } catch { status = "保存失败："+error.localizedDescription } }
    func append(_ value: String) { guard !value.isEmpty else { return }; text += (text.isEmpty ? "" : "\n\n") + value; save() }
    func pasteClipboard(){
        let board=NSPasteboard.general
        let urls=board.readObjects(forClasses:[NSURL.self],options:[.urlReadingFileURLsOnly:true]) as? [URL] ?? []
        if !urls.isEmpty{load(urls)}else if let text=board.string(forType:.string){append(text)}else if let image=NSImage(pasteboard:board){pasteImage(image)}
    }
    func pasteImage(_ image:NSImage){
        guard !busy else{status="正在导入，请稍候再粘贴图片";return}
        guard let cg=image.cgImage(forProposedRect:nil,context:nil,hints:nil),cg.width*cg.height<=70_000_000,let data=NSBitmapImageRep(cgImage:cg).representation(using:.png,properties:[:]),data.count<=64_000_000 else{status="剪贴板图片无法读取或过大";return}
        let url=FileManager.default.temporaryDirectory.appendingPathComponent("课堂粘贴-"+UUID().uuidString+".png")
        do{try data.write(to:url,options:.atomic);clipboardFiles.insert(url);load([url])}catch{status=error.localizedDescription}
    }
    func chooseImport() {
        let panel = NSOpenPanel(); panel.allowsMultipleSelection = true; panel.allowedContentTypes = NoteCodec.imports.compactMap { UTType(filenameExtension:$0) }
        if panel.runModal() == .OK { load(panel.urls) }
    }
    func load(_ urls: [URL]) {
        guard !busy else { status = "正在导入，请稍候再添加文件"; return }
        guard urls.count<=20 else{status="每批最多导入20个文件";return}
        busy = true;pending=[]
        let preview=UserDefaults.standard.object(forKey:"classroom.importPreview") as? Bool ?? true
        importTask=Task {
            defer { busy = false;importTask=nil;for url in urls where clipboardFiles.remove(url) != nil{try? FileManager.default.removeItem(at:url)} }
            var failures: [String] = []
            for (index,url) in urls.enumerated() {
                do {
                    try Task.checkCancellation()
                    status = "正在导入："+url.lastPathComponent+" · \(index+1)/\(urls.count)"
                    let worker=Task.detached(priority:.userInitiated) { try NoteCodec.read(url) }
                    let value=try await withTaskCancellationHandler(operation:{try await worker.value},onCancel:{worker.cancel()})
                    try Task.checkCancellation()
                    if value.trimmingCharacters(in:.whitespacesAndNewlines).isEmpty { failures.append(url.lastPathComponent+"：未提取到文字") }
                    else if preview{pending.append(ImportedNoteDraft(name:url.lastPathComponent,text:value))}
                    else{append("【"+url.lastPathComponent+"】\n"+value)}
                } catch is CancellationError{status="导入已取消，已完成的结果保留";if preview && !pending.isEmpty{showPreview=true};return}
                catch { failures.append(url.lastPathComponent+"："+error.localizedDescription) }
            }
            if preview && !pending.isEmpty{showPreview=true}
            status = failures.isEmpty ? (preview ? "导入完成，请检查预览后合并" : "导入完成，已保存为可编辑文字") : failures.joined(separator:"\n")
        }
    }
    @Published private(set) var sendingToMedCore = false
    func sendToMedCore() {
        let content = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !content.isEmpty, !sendingToMedCore else { return }
        sendingToMedCore = true
        Task {
            defer { sendingToMedCore = false }
            do {
                let result = try await ClassroomMedCore.shared.importNotes(content)
                status = "MedCore 私人知识点：新增 \(result.added) 条，重复 \(result.total - result.added) 条"
                DistributedNotificationCenter.default().postNotificationName(Notification.Name("MedCore.classroom.importedKnowledge"), object: nil, userInfo: nil, deliverImmediately: true)
            } catch { status = "导入失败：" + error.localizedDescription }
        }
    }
    func export(_ ext: String) {
        let panel = NSSavePanel(); panel.allowedContentTypes = [UTType(filenameExtension:ext) ?? .data]; panel.nameFieldStringValue = "课堂笔记."+ext
        guard panel.runModal() == .OK, let url = panel.url else { return }
        do { try NoteCodec.write(text,to:url); status = "已导出："+url.lastPathComponent; NSWorkspace.shared.activateFileViewerSelecting([url]) }
        catch { status = "导出失败："+error.localizedDescription }
    }
}

struct EditableNotes: NSViewRepresentable {
    @AppStorage("study.editor.pointSize") var size = 14
    @Binding var text: String
    var importFiles: ([URL])->Void
    var pasteImage:(NSImage)->Void = {_ in}
    func makeCoordinator()->Coordinator { Coordinator(self) }
    func makeNSView(context:Context)->NSScrollView {
        let scroll = NoteScrollView(); scroll.hasVerticalScroller = true; scroll.borderType = .bezelBorder
        let editor = DropEditor(); editor.isRichText = false; editor.allowsUndo = true; editor.font = .systemFont(ofSize:CGFloat(size))
        editor.layoutManager?.allowsNonContiguousLayout = true
        editor.usesFindBar=true
        scroll.findBarPosition = .aboveContent
        editor.isAutomaticSpellingCorrectionEnabled = true; editor.isContinuousSpellCheckingEnabled = true
        editor.maxSize = NSSize(width: CGFloat.greatestFiniteMagnitude, height: CGFloat.greatestFiniteMagnitude)
        editor.isVerticallyResizable = true; editor.isHorizontallyResizable = false; editor.autoresizingMask = [.width]
        editor.textContainer?.widthTracksTextView = true; editor.textContainerInset = NSSize(width:10,height:12)
        editor.registerForDraggedTypes([.fileURL,.string])
        editor.delegate = context.coordinator; editor.string = text; editor.importFiles = importFiles;editor.pasteImage=pasteImage
        scroll.documentView = editor;context.coordinator.editor=editor; return scroll
    }
    func updateNSView(_ scroll:NSScrollView,context:Context) {
        context.coordinator.owner = self
        guard let editor = scroll.documentView as? DropEditor else { return }
        editor.importFiles = importFiles
        editor.pasteImage = pasteImage
        let coordinator=context.coordinator
        if coordinator.renderedText != text || editor.font?.pointSize != CGFloat(size) {
            editor.synchronize(text:text,pointSize:CGFloat(size))
            if !editor.hasMarkedText() { coordinator.renderedText=text }
        }
    }
    final class NoteScrollView: NSScrollView {
        override func tile() {
            super.tile()
            guard let editor = documentView as? DropEditor else { return }
            // The entire visible page must accept the first click, even when the note is empty.
            let viewport = contentView.bounds.size
            guard viewport.width > 0, viewport.height > 0 else { return }
            if editor.minSize.height != viewport.height {
                editor.minSize = NSSize(width: 0, height: viewport.height)
            }
            if editor.frame.width != viewport.width || editor.frame.height < viewport.height {
                editor.setFrameSize(NSSize(width: viewport.width, height: max(editor.frame.height, viewport.height)))
            }
        }
    }
    class DropEditor: NSTextView {
        var importFiles: (([URL])->Void)?
        var pasteImage:((NSImage)->Void)?
        func synchronize(text: String, pointSize: CGFloat) {
            // AppKit owns the candidate text and its selection until the input method commits.
            guard !hasMarkedText() else { return }
            if font?.pointSize != pointSize {
                font = .systemFont(ofSize: pointSize)
                if window?.firstResponder === self { scrollRangeToVisible(selectedRange()) }
            }
            guard string != text else { return }
            let selection = selectedRange()
            string = text
            let length = text.utf16.count
            let start = min(selection.location, length)
            setSelectedRange(NSRange(location: start, length: min(selection.length, length - start)))
        }
        override func paste(_ sender:Any?){
            let board=NSPasteboard.general
            let urls=board.readObjects(forClasses:[NSURL.self],options:[.urlReadingFileURLsOnly:true]) as? [URL] ?? []
            if !urls.isEmpty{importFiles?(urls);return}
            if board.string(forType:.string)==nil,let image=NSImage(pasteboard:board){pasteImage?(image);return}
            super.paste(sender)
        }
        override func draggingEntered(_ sender:NSDraggingInfo)->NSDragOperation { files(sender).isEmpty ? super.draggingEntered(sender) : .copy }
        override func draggingUpdated(_ sender:NSDraggingInfo)->NSDragOperation { files(sender).isEmpty ? super.draggingUpdated(sender) : .copy }
        override func performDragOperation(_ sender:NSDraggingInfo)->Bool { let urls = files(sender); if urls.isEmpty { return super.performDragOperation(sender) }; importFiles?(urls); return true }
        private func files(_ sender:NSDraggingInfo)->[URL] { (sender.draggingPasteboard.readObjects(forClasses:[NSURL.self],options:[.urlReadingFileURLsOnly:true]) as? [URL]) ?? [] }
    }
    final class Coordinator:NSObject,NSTextViewDelegate {
        var owner:EditableNotes
        var renderedText: String?
        weak var editor:DropEditor?
        private var findObserver:NSObjectProtocol?
        init(_ owner:EditableNotes) {self.owner=owner;super.init();findObserver=NotificationCenter.default.addObserver(forName:.classroomEditorFind,object:nil,queue:.main){[weak self] note in guard let editor=self?.editor,editor.window?.isKeyWindow==true,!editor.isHiddenOrHasHiddenAncestor else{return};editor.window?.makeFirstResponder(editor);let item=NSMenuItem();switch note.object as? String{case "next":item.tag=NSTextFinder.Action.nextMatch.rawValue;case "previous":item.tag=NSTextFinder.Action.previousMatch.rawValue;case "selection":item.tag=NSTextFinder.Action.setSearchString.rawValue;default:item.tag=NSTextFinder.Action.showFindInterface.rawValue};editor.performFindPanelAction(item)}}
        deinit{if let findObserver{NotificationCenter.default.removeObserver(findObserver)}}
        func textDidChange(_ notification:Notification) { if let editor = notification.object as? NSTextView { let value=editor.string;renderedText=value;owner.text = value } }
    }
}
struct NotesWorkspace: View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var camera:Camera
    @ObservedObject var notebook: Notebook
    @ObservedObject var lecture:LectureRecorder
    @State private var tab = "课堂笔记"
    @AppStorage("medcore.library.directory") private var medcoreDirectory = ""
    @State private var learningExpanded = false
    @State private var compactHeight: CGFloat = 80

    @AppStorage("classroom.learningHeightFraction") private var learningFraction = 0.45
    @State private var aiSettings=false
    @State private var exportOptions=false
    @State private var exportFormat="docx"
    var body:some View {
        let _ = interfaceLocale
        
        VStack(alignment:.leading,spacing:10) {
            Picker("课堂工作区",selection:$tab) { ForEach(["课堂笔记","知识库","题库","应用与文件","设置"],id:\.self) { Text(LocalizedStringKey($0)) } }.pickerStyle(.segmented).labelsHidden().accessibilityLabel("课堂工作区")
            if tab == "课堂笔记" || tab == "知识库" || tab == "题库" {
                GeometryReader { area in
                    let total = max(1, area.size.height - 12)
                    let minimum = min(148, total * 0.45)
                    let maximum = max(minimum, total - min(190, total * 0.48))
                    ResizablePaneSize(saved:total*learningFraction,range:minimum...maximum,persist:{learningFraction=$0/total}) { height, change in
                    VStack(spacing: 0) {
                        ClassroomLearningPanel(camera: camera, insert: notebook.append, expanded: $learningExpanded)
                            .id(medcoreDirectory)
                            .frame(height: learningExpanded ? height : nil)
                            .onGeometryChange(for: CGFloat.self, of: { $0.size.height }) { measured in
                                if !learningExpanded { compactHeight = measured }
                            }
                        WorkspaceDivider(direction: .height, value: learningExpanded ? height : compactHeight) { proposed, ended in
                            if !learningExpanded { learningExpanded=true }
                            change(proposed, ended)
                        }.frame(height: 12)
                        tabContent.frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                    }
                    }
                }
            } else { tabContent }
        }.padding(12).frame(minWidth:440,idealWidth:540).textSelection(.enabled)
        .overlay{NativePasteBridge().allowsHitTesting(false)}
        .onChange(of: notebook.importID) { tab = "课堂笔记" }
        .sheet(isPresented:$aiSettings){VStack(alignment:.leading,spacing:16){HStack{Text("AI连接与转录校对").font(.title2);Spacer();Button("关闭"){aiSettings=false}.keyboardShortcut(.cancelAction)};AITranscriptRepair(notes:notebook,expanded:true);Spacer()}.padding(22).frame(width:680,height:430)}
        .sheet(isPresented:$notebook.showPreview){
            VStack(alignment:.leading,spacing:12){
                Text("导入预览").font(.title2)
                Text("选择需要合并的文件，可先编辑识别结果。以纯文本导入，表格保留制表符；不执行公式、宏或网页脚本。").font(.caption).foregroundStyle(.secondary)
                List{ForEach($notebook.pending){$draft in
                    DisclosureGroup{StudyTextEditor(text:$draft.text).frame(minHeight:160)}label:{Toggle(draft.name,isOn:$draft.included)}
                }}
                HStack{Button("取消",action:notebook.discardPreview);Spacer();Button("合并到课堂笔记",action:notebook.commitPreview).keyboardShortcut(.defaultAction)}
            }.padding(20).frame(width:780,height:600)
        }

        .onReceive(NotificationCenter.default.publisher(for:.classroomWorkspaceTab)){note in if let value=note.object as? String{tab=value}}
        .onReceive(NotificationCenter.default.publisher(for:.classroomFind)){note in guard NSApp.keyWindow?.sheetParent==nil else{return};if tab != "知识库" && tab != "题库"{tab="课堂笔记";DispatchQueue.main.async{NotificationCenter.default.post(name:.classroomEditorFind,object:note.object)}}}
        .onReceive(NotificationCenter.default.publisher(for:.classroomNoteAction)){note in
            switch note.object as? String {
            case "import":tab="课堂笔记";notebook.chooseImport()
            case "export":exportOptions=true
            case "ai":aiSettings=true
            case "paste":notebook.pasteClipboard();tab="课堂笔记"
            default:notebook.save()
            }
        }
        .sheet(isPresented:$exportOptions){VStack(alignment:.leading,spacing:18){Text("导出课堂笔记").font(.title2);Picker("格式",selection:$exportFormat){ForEach(NoteCodec.exports+["png","jpg"],id:\.self){Text($0.uppercased()).tag($0)}};HStack{Button("取消"){exportOptions=false};Spacer();Button("选择保存位置…"){exportOptions=false;DispatchQueue.main.async{if ["png","jpg"].contains(exportFormat){notebook.exportImages(exportFormat)}else{notebook.export(exportFormat)}}}.keyboardShortcut(.defaultAction)}}.padding(24).frame(width:420)}
        .onChange(of:notebook.text) { _, _ in notebook.save() }
    }
    @ViewBuilder private var tabContent: some View {
        VStack(alignment: .leading, spacing: 10) {
            switch tab {
            case "知识库": MedCoreLibrary(knowledge:true) { notebook.append($0); tab = "课堂笔记" }
            case "题库": MedCoreLibrary(knowledge:false) { notebook.append($0); tab = "课堂笔记" }
            case "应用与文件": ApplicationHub { notebook.chooseImport() }
            case "设置": WorkspaceSettings(camera:camera,showAI:{aiSettings=true})
            default:
                HStack(spacing:10){
                    Button("导入…"){notebook.chooseImport()}.disabled(notebook.busy)
                    if notebook.busy{Button("取消导入"){notebook.cancelImport()}}
                    Menu("导出"){
                        Menu("文档"){ForEach(["docx","pdf","doc","rtf","txt","html","md"],id:\.self){ext in Button(ext.uppercased()){notebook.export(ext)}}}
                        Menu("表格"){ForEach(["xlsx","csv","tsv"],id:\.self){ext in Button(ext.uppercased()){notebook.export(ext)}}}
                        Menu("数据"){ForEach(["json","jsonl"],id:\.self){ext in Button(ext.uppercased()){notebook.export(ext)}}}
                        Menu("图片"){Button("PNG 图片（含批注快照）"){notebook.exportImages("png")};Button("JPEG 图片（含批注快照）"){notebook.exportImages("jpg")}}
                    }
                    Button("存入 MedCore"){notebook.sendToMedCore()}
                        .disabled(notebook.text.isEmpty || notebook.sendingToMedCore)
                        .help("导入私人知识点。首行为标题，多条知识点可用独立的 --- 行分隔。")
                    Menu("更多"){
                        Button("复制笔记"){NSPasteboard.general.clearContents();NSPasteboard.general.setString(notebook.text,forType:.string)}
                        Button("保存当前批注快照"){notebook.addIllustration(camera.annotatedFrame)}
                        Divider();Button("AI连接与校对…"){aiSettings=true}
                    }
                    Spacer()
                    SystemShareButton(title:"分享笔记"){notebook.text.isEmpty ? []:[notebook.text]}.frame(width:85,height:26);AirDropButton{notebook.text.isEmpty ? []:[notebook.text]}.disabled(notebook.text.isEmpty)
                }
                EditableNotes(text:$notebook.text,importFiles:notebook.load,pasteImage:notebook.pasteImage)
                    .frame(minHeight: 96, maxHeight: .infinity)
                    .layoutPriority(1)
                Text(L(notebook.status)).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                Text(L("拖入文档或图片可识别导入 · 已保存\(notebook.illustrations.count)张批注快照")).font(.caption2).foregroundStyle(.secondary)
            }
        }
    }

}
