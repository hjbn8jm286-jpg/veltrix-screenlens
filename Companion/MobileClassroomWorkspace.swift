import SwiftUI
import PhotosUI
import CoreMedia
import Combine

@MainActor final class MobileWallInput {
    let camera: PhoneCamera
    let stage = MobileStage()
    let scenes: MobileScenes
    private var frames: AnyCancellable?
    init(slot: Int, camera: PhoneCamera) {
        self.camera = camera
        scenes = MobileScenes(channel: "画面\(slot)")
        frames = camera.frameStream.sink { [weak stage] image in stage?.receive(image) }
    }
}

@MainActor private final class MobileWallInputs: ObservableObject {
    private var inputs: [Int: MobileWallInput] = [:]
    func input(_ slot: Int, primary: PhoneCamera) -> MobileWallInput {
        if let existing = inputs[slot] { return existing }
        let source = slot == 1 ? primary : PhoneCamera(label: "画面\(slot)")
        let input = MobileWallInput(slot: slot, camera: source)
        inputs[slot] = input
        return input
    }
    func stopExtras() {
        for (slot, input) in inputs where slot != 1 {
            input.camera.stopWallReceiver()
        }
    }
}

struct MobileClassroomWorkspace:View {
    @ObservedObject var camera:PhoneCamera
    @Binding var immersive: Bool
    @StateObject private var inputs = MobileWallInputs()
    @State private var wall = ScreenWallRouting()
    @State private var connectingSlot = 1
    @StateObject private var notes=MobileNotebook()
    @StateObject private var library=MobileMedCore()
    @StateObject private var recorder=MobileLectureRecorder()
    @Environment(\.scenePhase) private var scenePhase
    @State private var captions=LiveCaptions()
    @StateObject private var speech=MobileSpeech()
    @State private var activeSlot=1
    @State private var mode=ScreenWallRouting.gridMode
    @State private var tab="课堂笔记"
    @State private var focused:Int?
    @State private var connections=false
    @State private var draft=""
    @State private var notesCollapsed=false
    @AppStorage("classroom.floatingNotesDocked") private var docked=false
    @State private var launchFailure: String?
    @State private var notesOffset=CGSize.zero
    @GestureState private var notesDrag=CGSize.zero
    @State private var photo:PhotosPickerItem?
    @AppStorage("classroom.language") private var language="zh-Hans"
    private let tabs=["课堂笔记","知识库","题库","应用与文件","设置"]
    var body:some View{GeometryReader{geometry in
        if let focused {
            receiver(focused,full:true)
                .frame(width: geometry.size.width, height: geometry.size.height)
                .background(.black)
                .overlay(alignment:.topLeading) {
                    Button("退出全屏"){ self.focused=nil }.keyboardShortcut(.escape,modifiers:[])
                        .padding(10).background(.regularMaterial,in:Capsule())
                        .padding(.leading,max(12,geometry.safeAreaInsets.leading)).padding(.top,max(12,geometry.safeAreaInsets.top))
                }
                .overlay(alignment:docked ? .trailing : .topTrailing) {
                    if docked {
                        Button { docked=false } label: { Image(systemName:"note.text").frame(width:44,height:52) }
                            .accessibilityLabel("展开课堂笔记").background(.regularMaterial,in:RoundedRectangle(cornerRadius:10))
                            .padding(.trailing,max(2,geometry.safeAreaInsets.trailing))
                    } else {
                        floatingNotes.padding(.trailing,max(12,geometry.safeAreaInsets.trailing)).padding(.top,max(12,geometry.safeAreaInsets.top))
                    }
                }
        } else{
            VStack(spacing:8) {
                HStack {
                    Button { connectingSlot=activeSlot;connections=true } label: {
                        if geometry.size.width < 520 {
                            Image(systemName: "cable.connector").frame(width:32, height:36).accessibilityLabel("连接设备")
                        } else { Label("连接设备", systemImage: "cable.connector") }
                    }
                    ScreenWallControls(wall:$wall,mode:$mode).fixedSize()
                    Spacer(minLength: 2)
                    PhotosPicker(selection:$photo,matching:.images){Image(systemName:"photo.badge.plus")}.accessibilityLabel("导入照片文字")
                }
                MobileRecordingBar(recorder: recorder, notes: notes, listening: speech.listening) {
                    Button(speech.listening ? L("停止转录") : L("单独转录")) {
                        if speech.listening { speech.stop() }
                        else {
                            Task { do {
                                try await speech.startMicrophone { value, final in
                                    captions.transcript(value); notes.updateTranscript(value, final: final)
                                }
                            } catch { notes.status=error.localizedDescription } }
                        }
                    }.disabled(recorder.recording || recorder.preparing)
                }
                if geometry.size.width>=800{HStack(alignment:.top,spacing:12){ScrollView{screens}.frame(maxWidth:.infinity);workspace.frame(width:min(420,geometry.size.width*0.38))}}else{ScrollView{screens};workspace.frame(minHeight:220,maxHeight:geometry.size.height*0.48)}
            }.padding(.horizontal,8)
        }
    }.onChange(of:focused){_,slot in immersive = slot != nil}.onDisappear{immersive=false}.environment(\.locale,Locale(identifier:language)).sheet(isPresented:$connections) {
        NavigationStack {
            Form {
                Picker("选择画面", selection: $connectingSlot) {
                    ForEach(wall.slots, id: \.self) { Text(L("画面\($0)")).tag($0) }
                }
                ScreenSourcePicker(wall: $wall, slot: connectingSlot)
                let origin = wall.origin(of: connectingSlot)
                MobileInputConnections(device: inputs.input(origin, primary: camera).camera)
                    .id(origin).task { inputs.input(origin, primary: camera).camera.start() }
            }.navigationTitle("连接设备").toolbar { Button("完成") { connections = false } }
        }
    }
    .sheet(item:$notes.share){share in MobileActivity(items:share.items)}
    .onOpenURL{url in
        guard url.isFileURL else{return}
        let access=url.startAccessingSecurityScopedResource();defer{if access{url.stopAccessingSecurityScopedResource()}}
        guard let size=try? url.resourceValues(forKeys:[.fileSizeKey]).fileSize,size<=64_000_000 else{notes.status="文件超过64MB或无法读取";return}
        if url.pathExtension.lowercased()=="json",let data=try? Data(contentsOf:url),let values=(try? JSONSerialization.jsonObject(with:data)) as? [[String:Any]],let first=values.first {
            if first["prompt"] is String,first["options"] is [String]{Task{await library.importFiles([url],knowledge:false);tab="题库"};return}
            if first["title"] is String,first["body"] is String{Task{await library.importFiles([url],knowledge:true);tab="知识库"};return}
        }
        notes.importFiles([url]);tab="课堂笔记"
    }
    .onChange(of:photo){_,item in Task{guard let data=try? await item?.loadTransferable(type:Data.self) else{return};do{let text=try await Task.detached(priority:.utility){try MobileNotebook.read(data,extension:"jpg")}.value;tab="课堂笔记";notes.importPreview=text;notes.showingImport=true}catch{notes.status=error.localizedDescription}}}
    .task {
        camera.link.requestCameraWhenConnected = true
        recorder.onTranscript={value,final in captions.transcript(value);notes.updateTranscript(value,final:final,label:recorder.transcriptSource)}
        recorder.frameProvider = { [weak inputs, weak camera, weak recorder] id in
            guard let inputs, let camera, let recorder else { return nil }
            let stage = inputs.input(recorder.sourceSlot, primary: camera).stage
            guard let image = stage.image?.cgImage else { return nil }
            return MobileRecordingFrame(image:image,drawing:stage.canvas.drawing,bounds:stage.canvas.bounds,enlargement:stage.settings.enlargement,history:stage.settings.repair != nil,time:CMClockGetTime(CMClockGetHostTimeClock()),session:id)
        }
    }
    .onChange(of: mode) { _, value in
        if let slot = ScreenWallRouting.single(value) { activeSlot = slot }
        else if value != ScreenWallRouting.gridMode && activeSlot > 2 { activeSlot = 1 }
    }
    .onChange(of: wall.origin(of: activeSlot), initial: true) { _, origin in
        if !recorder.recording && !recorder.preparing { recorder.sourceSlot = origin }
    }
    .onChange(of: recorder.recording) { _, recording in
        if !recording && !recorder.preparing { recorder.sourceSlot = wall.origin(of: activeSlot) }
    }
    .onChange(of:scenePhase){_,phase in if phase == .background {captions.stop()}}
    .onDisappear{inputs.stopExtras();captions.stop();speech.stop();if recorder.recording || recorder.preparing{recorder.stop()}}
    }
    private func input(_ slot: Int) -> MobileWallInput {
        inputs.input(wall.origin(of: slot), primary: camera)
    }

    @ViewBuilder private var screens: some View {
        if mode == ScreenWallRouting.gridMode {
            let count = wall.sources.count <= 4 ? 2 : 3
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 5), count: count), spacing: 6) {
                ForEach(wall.slots, id: \.self) { slot in tile(slot) }
            }
        } else if let slot = ScreenWallRouting.single(mode) { receiver(slot) }
        else {
            let layout = mode == "左右双画面" ? AnyLayout(HStackLayout(alignment: .top)) : AnyLayout(VStackLayout())
            layout { ForEach(1...2, id: \.self) { slot in
                if wall.origin(of: slot) == slot { receiver(slot) } else { tile(slot) }
            }}
        }
    }

    private func tile(_ slot: Int) -> some View {
        let origin = wall.origin(of: slot)
        let source = input(slot)
        return VStack(spacing: 2) {
            HStack(spacing: 2) {
                Button(L("画面\(slot)")) { activeSlot = slot }.font(.caption).lineLimit(1)
                Spacer(minLength: 0)
                ScreenSourcePicker(wall: $wall, slot: slot) { activeSlot = slot; connectingSlot = slot; connections = true }
                Button { activeSlot = slot; mode = "画面\(slot)" } label: { Image(systemName: "arrow.up.left.and.arrow.down.right") }
                    .accessibilityLabel("单独查看与编辑")
            }.font(.caption).buttonStyle(.borderless)
            MobileWallPreview(stage: source.stage)
                .aspectRatio(16/9, contentMode: .fit)
                .clipShape(RoundedRectangle(cornerRadius: 5))
                .onTapGesture(count: 2) { activeSlot=slot; focused=slot }
                .onTapGesture { activeSlot=slot }
        }.padding(4)
        .overlay { RoundedRectangle(cornerRadius: 7).strokeBorder(slot == activeSlot ? Color.accentColor : .clear).allowsHitTesting(false) }
        .task(id: origin) { source.camera.start() }
    }

    private func receiver(_ slot: Int, full: Bool = false) -> some View {
        let source = input(slot)
        return VStack(alignment: .leading, spacing: 5) {
            if !full {
                HStack {
                    Text(L("画面\(slot)")).font(.headline)
                    Button(activeSlot == slot ? L("已选中") : L("选为操作画面")) { activeSlot = slot }.font(.caption)
                    ScreenSourcePicker(wall: $wall, slot: slot) { activeSlot = slot; connectingSlot = slot; connections = true }
                    if wall.origin(of: slot) != slot { Text(String(format:L("同步画面 %d"),wall.origin(of:slot))).font(.caption) }
                }
            }
            MobileReceiverCanvas(active:activeSlot==slot,camera:source.camera,stage:source.stage,notes:notes,scenes:source.scenes,captions:captions,slot:slot,fullscreenMode:full) {
                activeSlot=slot; focused=slot
            }.id(wall.origin(of: slot))
        }.frame(maxWidth:.infinity).task(id:wall.origin(of:slot)) { source.camera.start() }
    }
    private var workspace:some View{VStack(spacing:4){ScrollView(.horizontal,showsIndicators:false){HStack{ForEach(tabs,id:\.self){name in Button{tab=name}label:{Text(LocalizedStringKey(name))}.buttonStyle(.bordered).tint(tab==name ? .accentColor:.secondary)}}}
        if ["课堂笔记","知识库","题库"].contains(tab){MobileLearningPanel(camera:input(activeSlot).camera,stage:input(activeSlot).stage,library:library,notes:notes)}
        switch tab{case "知识库":MobileLibraryPage(library:library,notes:notes,knowledge:true)
        case "题库":MobileLibraryPage(library:library,notes:notes,knowledge:false)
        case "设置":settings
        case "应用与文件":applications
        default:MobileNotesPage(notes:notes)}
    }.background(.thinMaterial,in:RoundedRectangle(cornerRadius:12))}
    private var floatingNotes:some View{VStack(alignment:.leading,spacing:8){HStack{Text("悬浮课堂笔记").font(.headline).frame(maxWidth:.infinity,alignment:.leading).frame(height:32).contentShape(Rectangle()).highPriorityGesture(DragGesture(minimumDistance:1,coordinateSpace:.global).updating($notesDrag){value,state,_ in state=value.translation}.onEnded{value in notesOffset.width += value.translation.width;notesOffset.height += value.translation.height});Button{docked=true;notesOffset = .zero}label:{Image(systemName:"sidebar.right").frame(width:32,height:40)}.accessibilityLabel("收起到侧边").buttonStyle(.plain);Button{notesCollapsed.toggle()}label:{Image(systemName:notesCollapsed ? "chevron.down":"chevron.up")}};if !notesCollapsed{ScrollView{Text(notes.text).textSelection(.enabled).frame(maxWidth:.infinity,alignment:.leading)}.frame(height:160);TextField("写一句，回车加入笔记",text:$draft).textFieldStyle(.roundedBorder).onSubmit{notes.append(draft);draft=""}}}.padding(12).frame(width:280).background(.ultraThinMaterial,in:RoundedRectangle(cornerRadius:14)).offset(x:notesOffset.width+notesDrag.width,y:notesOffset.height+notesDrag.height)}
    private var settings:some View{Form{Section("语言"){Picker("界面语言",selection:$language){Text("简体中文").tag("zh-Hans");Text("正體中文").tag("zh-Hant");Text("English").tag("en")}}
        Section("课堂"){Text("原生SwiftUI工作区 · PencilKit批注 · Vision文字识别 · 原生MedCore数据库");Text("每路画面独立取景、镜像、批注及冻结。笔记在本机保存；没有自动上传整个题库或笔记。").font(.caption)}
        MobileAISettings()
        MobileShortcutSettings()
        Section("系统与隔空投送"){Button("打开系统设置"){if let url=URL(string:UIApplication.openSettingsURLString){UIApplication.shared.open(url)}};Button("投送当前笔记"){notes.export("txt")};Text("在系统分享面板中选择隔空投送，并由你选择接收人。").font(.caption)}
        Section("版本"){Text(Bundle.main.object(forInfoDictionaryKey:"CFBundleShortVersionString") as? String ?? "开发版")}
    }}
    private var applications:some View{List{Section("文件与照片"){Text("在课堂笔记中导入文件，可预览校对后编辑。导出面板可保存到“文件”、云盘或隔空投送。");PhotosPicker(selection:$photo,matching:.images){Label("识别照片中的文字",systemImage:"photo")};Button("投送笔记文件"){notes.export("txt")}}
        Section("学习服务") {
            ForEach(StudyApp.all, id: \.name) { app in
                Button { Task { if !(await app.open()) { launchFailure = app.name } } } label: {
                    HStack { Text(verbatim: app.name); Spacer(); Image(systemName:"arrow.up.forward.app") }
                }
            }
        }
    }.alert("无法打开应用", isPresented:Binding(get:{launchFailure != nil},set:{if !$0 {launchFailure=nil}})){
        Button("好"){launchFailure=nil}
    } message:{Text((launchFailure ?? "") + " · " + L("请确认已安装此应用，并已从主屏幕打开过。"))}}
}

struct StudyApp {
    let name: String
    let scheme: String
    let universal: String
    static let all = [
        StudyApp(name:"ChatGPT", scheme:"chatgpt", universal:"https://chatgpt.com/"),
        StudyApp(name:"Claude", scheme:"claude", universal:"https://claude.ai/new"),
        StudyApp(name:"DeepSeek", scheme:"deepseek", universal:"https://chat.deepseek.com/"),
        StudyApp(name:"Grok", scheme:"grok", universal:"https://grok.com/"),
        StudyApp(name:"Google Drive", scheme:"googledrive", universal:"https://drive.google.com/drive/my-drive"),
        StudyApp(name:"Google Docs", scheme:"googledocs", universal:"https://docs.google.com/document/u/0/"),
        StudyApp(name:"Gmail", scheme:"googlegmail", universal:"https://mail.google.com/mail/u/0/")
    ]
    @MainActor func open(using launch: (URL, [UIApplication.OpenExternalURLOptionsKey:Any]) async -> Bool = { await UIApplication.shared.open($0, options:$1) }) async -> Bool {
        if let url = URL(string:scheme + "://"), await launch(url, [:]) { return true }
        guard let link = URL(string:universal) else { return false }
        return await launch(link, [.universalLinksOnly:true])
    }
}

private struct MobileInputConnections: View {
    @ObservedObject var device: PhoneCamera
    var body: some View {
        Section("Apple 设备") {
            NearbyControls(link: device.link)
            Button("使用Apple共享画面") { device.useAppleReceiver() }
            HStack {
                Button("请求前置摄像头") { device.link.requestFacing(true) }
                Button("请求后置摄像头") { device.link.requestFacing(false) }
            }
        }
        Section("通用直连") {
            MobileTLSControls(receiver: device.receiver)
            Button("使用通用直连画面") { device.useDirectReceiver() }.disabled(!device.receiver.connected)
        }
        Section("本机或 USB 相机") {
            Button("使用本机 / USB 相机") { device.startLocalReceiver() }
            Picker("本机摄像头", selection: $device.selected) {
                ForEach(device.devices, id: \.uniqueID) { Text($0.localizedName).tag($0.uniqueID) }
            }.onChange(of: device.selected) { _, id in if device.localReceiver { device.select(id) } }
        }
    }
}
