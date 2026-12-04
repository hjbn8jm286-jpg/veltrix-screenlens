import SwiftUI
import Combine

extension Notification.Name { static let classroomFocus=Notification.Name("classroom.focus.slot") }
extension Notification.Name { static let classroomShowNotes = Notification.Name("classroom.showNotes"); static let classroomSelectView = Notification.Name("classroom.selectView") }
private final class MacWallInputs: ObservableObject {
    private var inputs: [Int: Camera] = [:]
    private var transcripts: [Int: AnyCancellable] = [:]
    var onText: ((String) -> Void)?

    func camera(_ slot: Int) -> Camera {
        if let input = inputs[slot] { return input }
        let input = Camera(slot: slot)
        inputs[slot] = input
        transcripts[slot] = input.$textResultID.dropFirst().sink { [weak self, weak input] _ in
            if let input { self?.onText?(input.text) }
        }
        return input
    }
}

struct DualClassroomView:View {
    @Environment(\.locale) private var interfaceLocale
    @StateObject private var meeting = MeetingSession()
    @State private var meetingOpen = false
    @StateObject private var inputs = MacWallInputs()
    @State private var wall = ScreenWallRouting()
    @State private var pendingAction: String?
    @StateObject private var notebook=Notebook(slot:1)
    @State private var captions=LiveCaptions()
    @StateObject private var lecture=LectureRecorder()
    @State private var mode=ScreenWallRouting.gridMode
    @State private var activeSlot=1
    @State private var focused=false
    @AppStorage("classroom.notesWidth") private var notesWidth=540.0

    @AppStorage("classroom.scrollSensitivity") private var scrollSensitivity=1.6
    @State private var previousMode="上下双画面"
    private var activeCamera: Camera { inputs.camera(wall.origin(of: activeSlot)) }
    private var availableCamera: Camera {
        if activeCamera.frame != nil { return activeCamera }
        return wall.slots.lazy.map { inputs.camera(wall.origin(of: $0)) }.first { $0.frame != nil } ?? activeCamera
    }
    private var activeIsTile: Bool {
        mode == ScreenWallRouting.gridMode || (ScreenWallRouting.single(mode) == nil && wall.origin(of: activeSlot) != activeSlot)
    }
    var body:some View {
        let _ = interfaceLocale
        
        VStack(spacing:0){
            if !focused {
                HStack {
                LectureRecordingControls(mode: $mode, wall: $wall, recorder:lecture,image:{availableCamera.annotatedFrame},sourceSlot:{availableCamera.slot},sourceName:{"画面\(availableCamera.slot)"},notes:notebook)
                    Button { meetingOpen=true } label: { Label("远程课堂",systemImage:"person.3") }.padding(.trailing,10)
                }
            }
            GeometryReader { workspace in
            let maximum = max(440, workspace.size.width - 552)
            ResizablePaneSize(saved: notesWidth, range:440...maximum, persist:{notesWidth=$0}) { width, change in
            HStack(spacing:0) {
                GeometryReader { geometry in
                    ScrollViewReader { proxy in
                        ScrollView(mode=="左右双画面" ? [.vertical,.horizontal] : [.vertical]) {
                            cameraLayout(width:geometry.size.width,height:geometry.size.height)
                        }
                        .onReceive(NotificationCenter.default.publisher(for:.classroomSelectView)){ note in
                            guard let slot=note.object as? Int else{return}
                            activeSlot=slot
                            if ScreenWallRouting.single(mode) != nil { mode="画面\(slot)" }
                            withAnimation { proxy.scrollTo(slot,anchor:.top) }
                        }
                    }
                }.frame(minWidth:540)
                if !focused {
                    WorkspaceDivider(direction:.width, value:width, apply:change).frame(width:12)
                }
                NotesWorkspace(camera:activeCamera,notebook:notebook,lecture:lecture).frame(width:focused ? 0:width).clipped().opacity(focused ? 0:1).allowsHitTesting(!focused)
            }
            }
            }.frame(minWidth: focused ? 540 : 992)
        }
        .sheet(isPresented:$meetingOpen) { MeetingPanel(meeting:meeting,slots:Array(wall.slots)) }
        .onReceive(captions.$line.removeDuplicates().throttle(for:.milliseconds(450),scheduler:RunLoop.main,latest:true)) { value in meeting.caption(value) }
        .onAppear { meeting.currentPicture = { slot in inputs.camera(wall.origin(of:slot)).wallImage }; meeting.onPicture = { slot,name,image in inputs.camera(slot).receiveMeeting(name:name,image:image) } }
        .task { while !Task.isCancelled {
            if !meeting.outgoing.isEmpty { meeting.pump { slot in inputs.camera(wall.origin(of:slot)).wallImage } }
            do {try await Task.sleep(for:.milliseconds(meeting.outgoing.isEmpty ? 220 : 42))}catch{return}
        }}
        .onDisappear {captions.stop()}
        .onReceive(lecture.$partial.removeDuplicates()) {captions.transcript($0)}
        .overlay{ScrollResponsiveness(multiplier:scrollSensitivity).allowsHitTesting(false)}
        .overlay(alignment:.topLeading){if focused{LectureStatusBadge(recorder:lecture).padding(16)}}
        .overlay(alignment:.topTrailing){if focused{FloatingClassroomNotes(notebook:notebook).padding(.trailing,4).padding(.top,20)}}
        .toolbar(focused ? .hidden:.automatic,for:.windowToolbar)
        .onExitCommand{if focused{NotificationCenter.default.post(name:.classroomFocus,object:nil,userInfo:["slot":activeCamera.slot,"focus":false])}}
        .onReceive(NotificationCenter.default.publisher(for:NSWindow.didExitFullScreenNotification)){_ in if focused{NotificationCenter.default.post(name:.classroomFocus,object:nil,userInfo:["slot":activeCamera.slot,"focus":false])}}
        .onReceive(NotificationCenter.default.publisher(for:.classroomShowNotes)){_ in
            if focused { NotificationCenter.default.post(name:.classroomFocus,object:nil,userInfo:["slot":activeCamera.slot,"focus":false]) }
        }
        .onChange(of:mode){_,value in if let slot = ScreenWallRouting.single(value) { activeSlot=slot } else if value != ScreenWallRouting.gridMode && activeSlot > 2 { activeSlot=1 }}
        .onReceive(NotificationCenter.default.publisher(for:.classroomFocus)){note in
            guard let slot=note.userInfo?["slot"] as? Int,let focus=note.userInfo?["focus"] as? Bool else{return}
            guard focused != focus else{return}
            if focus, let window = NSApp.keyWindow ?? NSApp.mainWindow {
                ClassroomFullScreen.shared.enter(window) {
                    NotificationCenter.default.post(name:.classroomFocus,object:nil,userInfo:["slot":slot,"focus":false])
                }
            }
            if !focus { ClassroomFullScreen.shared.exit() }
            if focus{previousMode=mode;let display = activeCamera.slot == slot ? activeSlot : slot;mode="画面\(display)";activeSlot=display;focused=true}
            else{focused=false;mode=previousMode}
        }
        .onReceive(NotificationCenter.default.publisher(for:.classroomLectureAction)){_ in if lecture.recording{lecture.stop()}else{Task{await lecture.start(image:availableCamera.annotatedFrame,sourceSlot:availableCamera.slot,sourceName:"画面\(availableCamera.slot)")}}}
        .onReceive(NotificationCenter.default.publisher(for: .classroomAction)) { event in
            guard activeIsTile, let action = event.object as? String else { return }
            pendingAction = action
            mode = "画面\(activeSlot)"
        }
        .onOpenURL { url in
            guard activeIsTile else { return }
            if url.isFileURL { activeCamera.openImage(url); return }
            if url.scheme == "classroomlens", url.host == "import-note", let token = UUID(uuidString:url.lastPathComponent) {
                let board = NSPasteboard(name: .init("MedCore.ClassroomLens." + token.uuidString))
                if let text = board.string(forType: .string), !text.isEmpty {
                    notebook.append(text); board.releaseGlobally(); notebook.importID = UUID()
                }
            }
        }
        .onAppear {
            inputs.onText = notebook.append
            lecture.onTranscript={notebook.append($0);captions.transcript($0)}
            AppLifecycle.register(lecture)
            inputs.camera(1).startAutomatically()
        }
        .task { while !Task.isCancelled {try? await Task.sleep(for:.milliseconds(42));if lecture.recording && lecture.mode=="课堂画面"{let source=inputs.camera(lecture.pictureSlot);lecture.appendPicture(source.annotatedFrame,hostTime:source.frozen ? nil:source.frameHostTime)}} }
    }
    @ViewBuilder private func cameraLayout(width: CGFloat, height: CGFloat) -> some View {
        if mode == ScreenWallRouting.gridMode {
            let columns = wall.sources.count <= 4 ? 2 : 3
            let gap: CGFloat = 8
            let cellWidth = (width - gap * CGFloat(columns + 1)) / CGFloat(columns)
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: gap), count: columns), spacing: gap) {
                ForEach(wall.slots, id: \.self) { slot in tile(slot, width: cellWidth) }
            }.padding(gap).frame(width: width)
        } else {
            let side = mode == "左右双画面"
            let slots = ScreenWallRouting.single(mode).map { [$0] } ?? [1, 2]
            let layout = side ? AnyLayout(HStackLayout(alignment: .top, spacing: 8)) : AnyLayout(VStackLayout(spacing: 8))
            layout {
                ForEach(slots, id: \.self) { slot in
                    let cellWidth = side ? max(320, (width - 8) / 2) : width
                    if slots.count > 1 && wall.origin(of: slot) != slot {
                        tile(slot, width: cellWidth).frame(width: cellWidth)
                    } else {
                        card(slot, height: height, width: cellWidth).frame(width: cellWidth)
                    }
                }
            }
        }
    }

    private func tile(_ slot: Int, width: CGFloat) -> some View {
        let input = inputs.camera(wall.origin(of: slot))
        return VStack(alignment: .leading, spacing: 4) {
            HStack {
                Button(L("画面\(slot)")) { activeSlot = slot }
                    .buttonStyle(.plain).font(.headline)
                if input.slot != slot { Text(String(format: L("同步画面 %d"), input.slot)).font(.caption).foregroundStyle(.secondary) }
                Spacer(minLength: 1)
                ScreenSourcePicker(wall: $wall, slot: slot) { connect(slot) }
                Button { activeSlot = slot; mode = "画面\(slot)" } label: { Image(systemName: "arrow.up.left.and.arrow.down.right") }
                    .help("单独查看与编辑").accessibilityLabel("单独查看与编辑")
            }.controlSize(.small)
            MacWallPreview(camera: input)
                .frame(height: max(60, (width - 12) * 9 / 16))
                .clipShape(RoundedRectangle(cornerRadius: 6))
                .onTapGesture(count: 2) { activeSlot = slot; mode = "画面\(slot)" }
                .onTapGesture { activeSlot = slot }
                .dropDestination(for: URL.self) { urls, _ in
                    guard let file = urls.first else { return false }
                    activeSlot = slot; input.openImage(file); return true
                }
        }.padding(6).background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 9))
        .overlay { RoundedRectangle(cornerRadius: 9).strokeBorder(activeSlot == slot ? Color.accentColor.opacity(0.55) : .clear).allowsHitTesting(false) }
        .task(id: input.slot) { input.setupNearby() }
        .id(slot)
    }

    private func connect(_ slot: Int) {
        activeSlot = slot
        if mode == "画面\(slot)" {
            NotificationCenter.default.post(name:.classroomAction,object:"tools-devices")
        } else {
            pendingAction = "tools-devices"
            mode = "画面\(slot)"
        }
    }

    private func card(_ slot: Int, height: CGFloat, width: CGFloat) -> some View {
        let camera = inputs.camera(wall.origin(of: slot))
        return VStack(alignment:.leading,spacing:4){
            if !focused {
                HStack {
                    Text(L("画面\(slot)")).font(.headline)
                    Button(activeSlot == slot ? L("已选中") : L("选为操作画面")) { activeSlot=slot }.buttonStyle(.borderless)
                    ScreenSourcePicker(wall: $wall, slot: slot) { connect(slot) }
                    if camera.slot != slot { Text(String(format: L("同步画面 %d"), camera.slot)).font(.caption) }
                    Spacer()
                }.padding(.horizontal,12).padding(.top,8)
            }
            ClassroomView(camera:camera,notebook:notebook,captions:captions,active:activeSlot==slot,showsNotes:false,viewportWidth:max(320,width),viewportHeight:height,initialFocus:focused)
                .frame(width:max(320,width)).fixedSize(horizontal:false,vertical:true).id(camera.slot)
                .task {
                    if activeSlot == slot, let action = pendingAction {
                        pendingAction = nil
                        await Task.yield()
                        NotificationCenter.default.post(name:.classroomAction,object:action)
                    }
                }
        }.background(Color(nsColor:.controlBackgroundColor),in:RoundedRectangle(cornerRadius:12)).id(slot)
    }
}

private struct MacWallPreview: View {
    @ObservedObject var camera: Camera
    var body: some View {
            ZStack {
                Color.black
                if let image = camera.previewFrame {
                    WallPixels(owner: ObjectIdentifier(camera), image: { camera.wallImage },
                               changes: camera.previewChanges.map { camera.wallImage }.eraseToAnyPublisher())
                        .scaleEffect(x: camera.mirrorsPreviewInView ? -1 : 1, y: 1)
                        .overlay {
                            Canvas { context, size in
                                for stroke in camera.strokes {
                                    var path = Path()
                                    for (i, p) in stroke.points.enumerated() {
                                        let point = CGPoint(x: p.x * size.width, y: p.y * size.height)
                                        if i == 0 { path.move(to: point) } else { path.addLine(to: point) }
                                    }
                                    context.stroke(path, with: .color(Color(nsColor: stroke.color)), lineWidth: stroke.width * size.width)
                                }
                            }
                        }.aspectRatio(image.size, contentMode: .fit)
                } else { Text("等待画面").foregroundStyle(.white.opacity(0.7)).font(.caption) }
            }
    }
}
