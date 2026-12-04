import SwiftUI
import LiveKit

struct MeetingPanel: View {
    @ObservedObject var meeting: MeetingSession
    var slots: [Int] = []
    @Environment(\.dismiss) private var dismiss
    @AppStorage("meeting.server") private var address="http://127.0.0.1:7888"
    @AppStorage("meeting.name") private var name=""
    @State private var hostKey=""
    @State private var code=""
    @State private var message=""
    @State private var create=false
    @State private var confirmEnd=false
    var body:some View {
        VStack(alignment:.leading,spacing:10){
            HStack {Label("远程课堂",systemImage:"person.3.fill").font(.title2.bold());Spacer();Button("收起"){dismiss()} }
            if meeting.seat != nil {
                HStack {Text(meeting.network).font(.caption).foregroundStyle(.secondary);if meeting.state.activeRecordings>0 {Label("正在录制课堂",systemImage:"record.circle.fill").font(.caption).foregroundStyle(.red)}}
            }
            ScrollView {VStack(alignment:.leading,spacing:12){
                if meeting.seat == nil { admission } else { classroom }
                if !meeting.status.isEmpty{Text(meeting.status).foregroundStyle(.secondary).textSelection(.enabled)}
            }.frame(maxWidth:.infinity,alignment:.leading).padding(2)}
        }.padding()
        #if os(macOS)
        .frame(minWidth:620,idealWidth:720,minHeight:510,idealHeight:660)
        #endif
        .confirmationDialog("结束所有人的课堂？",isPresented:$confirmEnd){Button("结束课堂",role:.destructive){meeting.perform{try await meeting.leave()}}}
    }
    @ViewBuilder private var admission:some View {
        #if os(macOS)
        Picker("入会方式",selection:$create){Text("邀请码入会").tag(false);Text("创建课堂").tag(true)}.pickerStyle(.segmented)
        #endif
        TextField("会议服务地址",text:$address).textFieldStyle(.roundedBorder)
            #if os(iOS)
            .textInputAutocapitalization(.never).keyboardType(.URL).autocorrectionDisabled()
            #endif
        TextField("显示姓名",text:$name).textFieldStyle(.roundedBorder)
        if create { SecureField("主持凭据（本机服务可留空）",text:$hostKey).textFieldStyle(.roundedBorder) }
        else { TextField("一次性邀请码",text:$code).textFieldStyle(.roundedBorder).autocorrectionDisabled() }
        Button(create ? L("创建课堂"):L("加入课堂")){
            meeting.perform { try await meeting.enter(address:address.trimmingCharacters(in:.whitespacesAndNewlines),name:name,code:code,hostKey:hostKey,create:create);hostKey="";code="" }
        }.buttonStyle(.borderedProminent).disabled(meeting.busy || name.trimmingCharacters(in:.whitespacesAndNewlines).isEmpty || (!create && code.isEmpty))
        #if os(macOS)
        if create && ["http://127.0.0.1:7888","http://127.0.0.1:7898"].contains(address) {
            HStack {
            Button("启动本机会议服务"){
                address="http://127.0.0.1:7888"
                if let root=Bundle.main.resourceURL {NSWorkspace.shared.open(root.appendingPathComponent("MeetingService/local.command"))}
            }
            Button("启动局域网会议服务"){
                address="http://127.0.0.1:7898"
                if let root=Bundle.main.resourceURL {NSWorkspace.shared.open(root.appendingPathComponent("MeetingService/lan.command"))}
            }}
            if address.hasSuffix(":7898"){
                Button("在访达中显示手机信任证书"){
                    let cert=FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/ClassroomLens/MeetingService-LAN/ClassroomLens-CA.crt")
                    NSWorkspace.shared.activateFileViewerSelecting([cert])
                }
            }
        }
        #endif
    }
    @ViewBuilder private var classroom:some View {
        if meeting.isAdmin {
            HStack { Button("邀请旁听者"){command("invite",["role":"listener"])};Button("邀请移动机位"){command("invite",["role":"camera"])} }
            if !meeting.invite.isEmpty {if meeting.invitationAddress=="http://127.0.0.1:7888" {Text("本机邀请码仅用于这台 Mac").font(.caption)};HStack{Text(meeting.invite).font(.system(.headline,design:.monospaced)).textSelection(.enabled); ShareLink(item:meeting.invitationAddress+"\n"+meeting.invite){Label("分享邀请",systemImage:"square.and.arrow.up")}};Text("邀请码十分钟内有效，仅可使用一次").font(.caption)}
            #if os(macOS)
            GroupBox("向旁听端直播的画面"){
                LazyVGrid(columns:[GridItem(.adaptive(minimum:95))],alignment:.leading) {ForEach(slots,id:\.self){i in
                    Toggle(L("画面\(i)"),isOn:Binding(get:{meeting.outgoing.contains(i)},set:{value in meeting.perform{try await meeting.publish(slot:i,enabled:value)}}))
                }}.padding(4)
            }
            #endif
        }
        if meeting.isAdmin || meeting.seat?.role=="camera" {
            HStack {
                Button(meeting.mic ? L("关闭麦克风"):L("打开麦克风")){meeting.perform{try await meeting.setMic(!meeting.mic)}}
                if !meeting.isAdmin {Button(meeting.cameraOn ? L("停止回传画面"):L("回传手机相机")){meeting.perform{try await meeting.setCamera(!meeting.cameraOn)}}}
            }
        }
        if meeting.cameraOn {Button("切换前后相机"){meeting.perform{try await meeting.flipCamera()}}}
        if !meeting.isAdmin {Toggle("播放课堂声音",isOn:$meeting.listening)}
        if !meeting.videos.isEmpty {
            LazyVGrid(columns:[GridItem(.adaptive(minimum:160))],spacing:8) {ForEach(meeting.videos){video in
                VStack(alignment:.leading) {
                    SwiftUIVideoView(video.track,layoutMode:.fit).aspectRatio(16/9,contentMode:.fit).background(.black)
                    Text(video.name).font(.caption)
                    #if os(macOS)
                    if meeting.isAdmin {Menu("接入本地画面"){ForEach(slots,id:\.self){slot in Button(L("画面\(slot)")){meeting.attach(video,to:slot)}};ForEach(meeting.attached.keys.filter{meeting.attached[$0]==video.id}.sorted(),id:\.self){slot in Button(L("断开")+" "+L("画面\(slot)")){meeting.detach(slot)}}}}
                    #endif
                }
            }}
        }
        if !meeting.liveCaption.isEmpty {Label(meeting.liveCaption,systemImage:"captions.bubble").textSelection(.enabled)}
        DisclosureGroup("成员与权限") {
            ForEach(meeting.state.members){m in HStack {
                Text(m.name);Text(m.role=="admin" ? L("管理员"):m.role=="camera" ? L("机位"):L("旁听")).font(.caption)
                if m.hand==1{Image(systemName:"hand.raised.fill")}
                Spacer()
                if meeting.isAdmin && m.role != "admin" {
                    Menu("管理"){
                        Button(m.record==1 ? L("撤销录像权限"):L("允许课堂录像")){command("permission",["target":m.id,"kind":"video","on":m.record==0])}
                        Button(m.audio_record==1 ? L("撤销录音权限"):L("允许课堂录音")){command("permission",["target":m.id,"kind":"audio","on":m.audio_record==0])}
                        if m.role=="camera"{Button(meeting.forwardedAudio==m.id ? L("停止转播声音"):L("转播此机位声音")){meeting.perform{try await meeting.setForwardedAudio(meeting.forwardedAudio==m.id ? nil:m.id)}}}
                        Button("移出课堂",role:.destructive){command("remove",["target":m.id])}
                    }
                }
            }}
            if meeting.isAdmin {Button("查看出勤记录"){command("audit")};if !meeting.audit.isEmpty {Text(meeting.audit).font(.caption).textSelection(.enabled)}}
            else {let raised=meeting.state.members.first{$0.id==meeting.seat?.id}?.hand==1;Button(raised ? L("放下手"):L("举手")){command("hand",["on":!raised])}}
        }
        if meeting.canRecord {
            DisclosureGroup("会议录制"){
                HStack{Button("录制课堂音画"){command("record",["audio":false])}.disabled(!meeting.canRecordVideo);Button("仅录课堂声音"){command("record",["audio":true])}.disabled(!meeting.canRecordAudio);Button("停止录制"){command("stop")}}
                ForEach(meeting.state.recordings){file in if file.active==1 {Label("正在录制课堂",systemImage:"record.circle").foregroundStyle(.red)} else {Button(L("导出")+" · "+String(file.id.suffix(6))){meeting.perform {
                    let url=try await meeting.download(file.id)
                    #if os(macOS)
                    let save=NSSavePanel();save.nameFieldStringValue=url.lastPathComponent;if save.runModal() == .OK,let destination=save.url{try Data(contentsOf:url,options:.mappedIfSafe).write(to:destination,options:.atomic)}
                    #else
                    exported=url
                    #endif
                }}}}
                #if os(iOS)
                if let exported{ShareLink(item:exported){Label("存储或分享录制",systemImage:"square.and.arrow.up")}}
                #endif
            }
        }
        DisclosureGroup("课堂聊天") {
            ForEach(meeting.state.chat){item in Text(item.name+" · "+item.text).frame(maxWidth:.infinity,alignment:.leading).textSelection(.enabled)}
            HStack{TextField("发给课堂成员",text:$message).textFieldStyle(.roundedBorder).onSubmit(send);Button("发送",action:send)}
        }
        Button(meeting.isAdmin ? L("结束课堂"):L("离开课堂"),role:.destructive){
            if meeting.isAdmin{confirmEnd=true}else{meeting.perform{try await meeting.leave()}}
        }.disabled(meeting.busy)
    }
    #if os(iOS)
    @State private var exported: URL?
    #endif
    private func command(_ op:String,_ data:[String:Any]=[:]) { meeting.perform{try await meeting.action(op,data)} }
    private func send(){let value=message;guard !value.isEmpty else{return};meeting.perform{try await meeting.action("chat",["text":value]);if message==value{message=""}}}
}
