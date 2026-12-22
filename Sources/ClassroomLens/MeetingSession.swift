import AVFoundation
import Combine
import CoreImage
import ImageIO
import Foundation
import LiveKit

struct MeetingMember: Codable, Identifiable {
    let id, name, role: String
    let record, audio_record, hand: Int
}
struct MeetingMessage: Codable, Identifiable { let id: Int; let text, name: String }
struct MeetingFile: Codable, Identifiable { let id: String; let audio, active: Int }
struct MeetingSnapshot: Codable {
    var members: [MeetingMember] = []
    var caption = ""
    var seq = 0
    var chat: [MeetingMessage] = []
    var recordings: [MeetingFile] = []
    var activeRecordings = 0
}
struct MeetingSeat: Codable { let session, id, room, role: String }
struct MeetingMedia: Codable { let url, down: String; let up: String? }
struct MeetingVideo: Identifiable { let id, name, member: String; let track: VideoTrack }

private final class MeetingAudioForwarder: AudioRenderer, @unchecked Sendable {
    func render(pcmBuffer: AVAudioPCMBuffer) { AudioManager.shared.mixer.capture(appAudio: pcmBuffer) }
}

#if os(macOS)
private final class MeetingInputRenderer: NSObject, VideoRenderer, @unchecked Sendable {
    let isAdaptiveStreamEnabled = true
    let adaptiveStreamSize = CGSize(width:1920,height:1080)
    let work: LatestFrameWorker<VideoFrame>
    init(deliver: @escaping (CGImage) -> Void) {
        let ci = CIContext(options:[.cacheIntermediates:false])
        let main = LatestFrameWorker<CGImage>(queue:.main,process:deliver)
        work = LatestFrameWorker(queue:DispatchQueue(label:"meeting.camera.import",qos:.userInteractive)) { frame in
            guard let pixel=frame.toCVPixelBuffer() else {return}
            let orientation: CGImagePropertyOrientation
            switch frame.rotation { case ._90: orientation = .right; case ._180: orientation = .down; case ._270: orientation = .left; default: orientation = .up }
            let image=CIImage(cvPixelBuffer:pixel).oriented(orientation)
            if let cg=ci.createCGImage(image,from:image.extent) {main.submit(cg)}
        }
    }
    func render(frame: VideoFrame) { work.submit(frame) }
}

private final class MeetingPictureOutput {
    var publication: LocalTrackPublication?
    let work: LatestFrameWorker<CGImage>
    private weak var previous: CGImage?
    init(_ track: LocalVideoTrack) {
        let context=CIContext(options:[.cacheIntermediates:false])
        var pool: CVPixelBufferPool?
        var size=CGSize.zero
        work=LatestFrameWorker(queue:DispatchQueue(label:"meeting.camera.publish",qos:.userInitiated)) { cg in
            let scale=min(1,1920.0/Double(max(cg.width,cg.height)))
            let w=max(2,Int(Double(cg.width)*scale)/2*2), h=max(2,Int(Double(cg.height)*scale)/2*2)
            if size != CGSize(width:w,height:h) {
                let attrs=[kCVPixelBufferPixelFormatTypeKey:kCVPixelFormatType_32BGRA,kCVPixelBufferWidthKey:w,kCVPixelBufferHeightKey:h,kCVPixelBufferIOSurfacePropertiesKey:[:]] as CFDictionary
                guard CVPixelBufferPoolCreate(nil,nil,attrs,&pool)==kCVReturnSuccess else{return}
                size=CGSize(width:w,height:h)
            }
            var pixel:CVPixelBuffer?
            guard let pool,CVPixelBufferPoolCreatePixelBuffer(nil,pool,&pixel)==kCVReturnSuccess,let pixel else{return}
            let image=CIImage(cgImage:cg).transformed(by:CGAffineTransform(scaleX:CGFloat(w)/CGFloat(cg.width),y:CGFloat(h)/CGFloat(cg.height)))
            context.render(image,to:pixel)
            (track.capturer as? BufferCapturer)?.capture(pixel)
        }
    }
    private var lastFrame: TimeInterval = 0
    func send(_ image: CGImage) {
        let now = ProcessInfo.processInfo.systemUptime
        guard previous !== image || now - lastFrame >= 0.4 else { return }
        previous = image
        lastFrame = now
        work.submit(image)
    }
}
#endif

@MainActor final class MeetingSession: ObservableObject {
    @Published var seat: MeetingSeat?
    @Published var state=MeetingSnapshot()
    @Published private(set) var liveCaption=""
    private var captionSequence = -1
    private var subtitleReader: Task<Void,Never>?
    private var subtitleWriter: Task<Void,Never>?
    private var subtitleSocket: URLSessionWebSocketTask?
    @Published var status=""
    @Published var network=""
    @Published var invite=""
    @Published var invitationAddress=""
    @Published var audit=""
    @Published var busy=false
    @Published var mic=false
    @Published var cameraOn=false
    @Published var listening=true
    @Published private(set) var videos:[MeetingVideo]=[]
    @Published private(set) var outgoing:Set<Int>=[]
    @Published private(set) var forwardedAudio:String?
    @Published private(set) var attached:[Int:String]=[:]
    private var base:URL?
    private var down:Room?, up:Room?
    private var polling:Task<Void,Never>?
    private let audioForwarder=MeetingAudioForwarder()
    private var forwardedTrack:RemoteAudioTrack?
    private var ownerMixer:Float?
    private var generation=UUID()
    #if os(macOS)
    private var outputs:[Int:MeetingPictureOutput]=[:]
    private var imports:[Int:(VideoTrack,MeetingInputRenderer)]=[:]
    var currentPicture: ((Int) -> CGImage?)?
    var onPicture:((Int,String,CGImage?)->Void)?
    #endif
    var prepareCamera: ((Bool) async -> Void)?
    private var myMembership: MeetingMember? { state.members.first(where:{$0.id==seat?.id}) }
    var canRecordVideo:Bool { myMembership?.record==1 }
    var canRecordAudio:Bool { myMembership?.audio_record==1 }
    var canRecord:Bool {canRecordVideo || canRecordAudio}
    var isAdmin:Bool { seat?.role=="admin" }

    final class NoRedirect: NSObject, URLSessionTaskDelegate {
        func urlSession(_ session: URLSession,task: URLSessionTask,willPerformHTTPRedirection response: HTTPURLResponse,newRequest request: URLRequest,completionHandler: @escaping (URLRequest?)->Void){ completionHandler(nil) }
    }
    private let http=URLSession(configuration:.ephemeral,delegate:NoRedirect(),delegateQueue:nil)
    private func call(_ action:String,_ body:[String:Any]=[:],credential:String?=nil) async throws -> Data {
        guard let base else {throw NoteError(text:"请先填写会议服务地址")}
        var req=URLRequest(url:base.appendingPathComponent("v1/"+action))
        req.httpMethod="POST";req.timeoutInterval=20;req.setValue("application/json",forHTTPHeaderField:"Content-Type")
        if let token=credential ?? seat?.session {req.setValue("Bearer "+token,forHTTPHeaderField:"Authorization")}
        req.httpBody=try JSONSerialization.data(withJSONObject:body)
        let (data,response)=try await http.data(for:req)
        guard let r=response as? HTTPURLResponse else{throw URLError(.badServerResponse)}
        guard r.statusCode==200 else{throw NSError(domain:"ScreenLensMeeting",code:r.statusCode,userInfo:[NSLocalizedDescriptionKey:String(data:data,encoding:.utf8) ?? "会议服务不可用"])}
        return data
    }
    func enter(address:String,name:String,code:String,hostKey:String,create:Bool) async throws {
        guard seat==nil, let url=URL(string:address),let host=url.host,
              url.user==nil,url.password==nil,url.query==nil,url.fragment==nil,
              url.scheme=="https" || (url.scheme=="http" && ["127.0.0.1","localhost","::1","[::1]"].contains(host))
        else{throw NoteError(text:"公网会议需要 HTTPS 地址，本机可用 http://127.0.0.1:7888")}
        base=url
        var key=hostKey
        #if os(macOS)
        if create,key.isEmpty,["http://127.0.0.1:7888","http://127.0.0.1:7898"].contains(url.absoluteString) {
            let file=FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/ClassroomLens/"+(url.port==7898 ? "MeetingService-LAN":"MeetingService")+"/credentials.json")
            if let bytes=try? Data(contentsOf:file),let values=try? JSONDecoder().decode([String:String].self,from:bytes){key=values["host"] ?? ""}
        }
        #endif
        let data=try await call(create ? "create":"join",["name":name,"code":code],credential:create ? key:nil)
        seat=try JSONDecoder().decode(MeetingSeat.self,from:data)
        do {
            let media=try JSONDecoder().decode(MeetingMedia.self,from:try await call("media"))
            let opts=RoomOptions(adaptiveStream:true,dynacast:true)
            let stage=Room(roomOptions:opts);down=stage
            try await stage.connect(url:media.url,token:media.down)
            if let token=media.up {
                let inputs=Room(roomOptions:opts);up=inputs
                try await inputs.connect(url:media.url,token:token)
            }
            generation=UUID();let id=generation
            listenForCaptions(id)
            polling=Task { [weak self] in
                while !Task.isCancelled {
                    guard let self, self.generation==id else{return}
                    let start=Date()
                    do {
                        self.flushCaption()
                        let snapshot=try JSONDecoder().decode(MeetingSnapshot.self,from:try await self.call("state"))
                        guard self.generation==id else{return}
                        self.applyCaption(seq:snapshot.seq,text:snapshot.caption);self.state=snapshot;self.refreshTracks()
                        try await self.recoverMedia()
                        let rooms=[self.down,self.up].compactMap{$0}
                        let connected=rooms.allSatisfy{$0.connectionState == .connected}
                        let weakSignal=rooms.contains{$0.localParticipant.connectionQuality == .poor}
                        self.network = connected ? (weakSignal ? L("弱网") : L("已连接"))+" · API "+String(Int(-start.timeIntervalSinceNow*1000))+" ms" : L("媒体重连中")
                    } catch {
                        guard self.generation==id else{return}
                        if (error as NSError).domain=="ScreenLensMeeting", (error as NSError).code==401 {
                            self.status=L("会议已结束或你已被移出");await self.clear();return
                        }
                        self.network=L("控制连接中断，正在重试")
                    }
                    try? await Task.sleep(for:.seconds(1))
                }
            }
        } catch { let original=error;_ = try? await call("leave");await clear();throw original }
    }
    private var retryAfter = Date.distantPast
    private var retryDelay: TimeInterval = 1
    private func recoverMedia() async throws {
        guard let down, Date() >= retryAfter else { return }
        let stageLost = down.connectionState == .disconnected
        let inputsLost = up?.connectionState == .disconnected
        guard stageLost || inputsLost else { retryDelay=1; return }
        retryAfter = Date().addingTimeInterval(retryDelay)
        retryDelay = min(12, retryDelay * 2)
        let media = try JSONDecoder().decode(MeetingMedia.self, from:try await call("media"))
        if stageLost {
            try await down.connect(url:media.url,token:media.down)
            if isAdmin {
                #if os(macOS)
                let slots = outgoing.sorted()
                outputs.removeAll(); outgoing.removeAll()
                for slot in slots { try await publish(slot:slot,enabled:true) }
                #endif
                try await setMic(mic)
            }
        }
        if inputsLost, let up, let token=media.up {
            try await up.connect(url:media.url,token:token)
            if seat?.role=="camera" {
                if cameraOn { try await setCamera(true) }
                if mic { try await setMic(true) }
            }
        }
    }
    private func refreshTracks(){
        let room=isAdmin ? up:down
        let peers=room?.remoteParticipants.values.map{$0} ?? []
        let items=peers.flatMap{p in p.videoTracks.compactMap{ pub -> MeetingVideo? in
            guard let t=pub.track as? VideoTrack else{return nil}
            return MeetingVideo(id:pub.sid.stringValue,name:(p.name ?? "")+" · "+pub.name,member:p.identity?.stringValue ?? "",track:t)
        }}.sorted{$0.id<$1.id}
        if videos.map(\.id) != items.map(\.id) || zip(videos,items).contains(where:{ $0.track !== $1.track }){videos=items}
        let audio=peers.flatMap{p in p.audioTracks.compactMap{($0.track as? RemoteAudioTrack).map{(p.identity?.stringValue ?? "",$0)}}}
        if !isAdmin {for (_,t) in audio {t.volume=listening ? 1:0}}
        if let id=forwardedAudio {
            let current=audio.first{$0.0==id}?.1
            if forwardedTrack !== current {
                forwardedTrack?.remove(audioRenderer:audioForwarder);forwardedTrack=current;current?.add(audioRenderer:audioForwarder)
            }
        }
        #if os(macOS)
        for (slot,id) in attached where !items.contains(where:{$0.id==id}) {detach(slot)}
        #endif
    }
    func action(_ op:String,_ args:[String:Any]=[:]) async throws {
        let result=try await call(op,args)
        if op=="invite", let response=try JSONSerialization.jsonObject(with:result) as? [String:Any] {
            invite=response["code"] as? String ?? ""
            invitationAddress=response["address"] as? String ?? base?.absoluteString ?? ""
        }
        if op=="audit" {
            let rows=(try JSONSerialization.jsonObject(with:result) as? [String:Any])?["visits"] as? [[String:Any]] ?? []
            let date=DateFormatter();date.dateStyle = .short;date.timeStyle = .medium
            audit=rows.map{row in let t=date.string(from:Date(timeIntervalSince1970:(row["joined"] as? Double) ?? 0))
                return "\(t) · \(row["name"] ?? "") · \(row["lane"] as? String == "down" ? L("旁听"):L("机位")) · \(row["seconds"] ?? 0) s"
            }.joined(separator:"\n")
            if rows.isEmpty{audit=L("尚无媒体连接记录")}
        }
    }
    func download(_ id:String) async throws -> URL {
        guard let base,let seat else{throw URLError(.notConnectedToInternet)}
        var r=URLRequest(url:base.appendingPathComponent("files/"+id));r.setValue("Bearer "+seat.session,forHTTPHeaderField:"Authorization")
        let (tmp,response)=try await http.download(for:r)
        guard (response as? HTTPURLResponse)?.statusCode==200 else{throw NoteError(text:"请先停止录制并等待文件完成")}
        let name="ScreenLens-"+id+(state.recordings.first{$0.id==id}?.audio==1 ? ".ogg":".mp4")
        let target=FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at:target,withIntermediateDirectories:true)
        let url=target.appendingPathComponent(name);try FileManager.default.moveItem(at:tmp,to:url);return url
    }
    func setMic(_ value:Bool) async throws {
        guard let room=isAdmin ? down:up else{return}
        if isAdmin {
            if ownerMixer==nil {ownerMixer=AudioManager.shared.mixer.micVolume}
            AudioManager.shared.mixer.micVolume=value ? 1:0
        }
        _ = try await room.localParticipant.setMicrophone(enabled:value || forwardedAudio != nil)
        mic=value
        syncTrack(value ? "publish" : "mute", kind:"audio", trackKey:"local-audio", label:"microphone")
    }
    func setForwardedAudio(_ id:String?) async throws {
        guard isAdmin else{return}
        let previous=forwardedAudio;forwardedAudio=id
        do {try await setMic(mic)} catch {forwardedAudio=previous;throw error}
        forwardedTrack?.remove(audioRenderer:audioForwarder);forwardedTrack=nil;refreshTracks()
    }
    func setCamera(_ value:Bool) async throws {
        guard let up,seat?.role=="camera" else{return}
        if value {await prepareCamera?(true)}
        do { _=try await up.localParticipant.setCamera(enabled:value);cameraOn=value }
        catch { if value {await prepareCamera?(false)};throw error }
        if !value {await prepareCamera?(false)}
        syncTrack(value ? "publish" : "stop", kind:"video", trackKey:"local-camera", label:"camera")
    }
    func flipCamera() async throws {
        if let track=up?.localParticipant.videoTracks.first?.track as? LocalVideoTrack,
           let capturer=track.capturer as? CameraCapturer { _=try await capturer.switchCameraPosition() }
    }
    private var pendingCaption:String?
    func caption(_ text:String) {
        guard isAdmin else{return}
        pendingCaption=text;flushCaption()
    }
    private func flushCaption() {
        guard pendingCaption != nil, subtitleWriter == nil, isAdmin else{return}
        let id=generation
        subtitleWriter=Task {
            defer {if generation==id {subtitleWriter=nil}}
            while !Task.isCancelled, generation==id, let value=pendingCaption {
                do {try await action("caption",["text":value])}catch{return}
                guard generation==id else{return}
                if pendingCaption==value{pendingCaption=nil}
            }
        }
    }
    private func applyCaption(seq:Int,text:String){
        guard seq>captionSequence else{return}
        captionSequence=seq;liveCaption=text
    }
    private func listenForCaptions(_ generationID:UUID) {
        guard let base,let seat,var url=URLComponents(url:base.appendingPathComponent("v1/captions"),resolvingAgainstBaseURL:false) else{return}
        url.scheme=base.scheme=="https" ? "wss":"ws"
        guard let endpoint=url.url else{return}
        var request=URLRequest(url:endpoint);request.setValue("Bearer "+seat.session,forHTTPHeaderField:"Authorization")
        subtitleReader=Task { [weak self] in
            while !Task.isCancelled,let self,self.generation==generationID {
                let socket=self.http.webSocketTask(with:request)
                self.subtitleSocket=socket;socket.resume()
                do {while !Task.isCancelled {
                    let message=try await socket.receive()
                    guard self.generation==generationID else{return}
                    if case let .string(value)=message,let object=try? JSONSerialization.jsonObject(with:Data(value.utf8)) as? [String:Any],
                       let seq=object["seq"] as? Int,let caption=object["caption"] as? String {self.applyCaption(seq:seq,text:caption)}
                }}catch{}
                socket.cancel(with:.goingAway,reason:nil)
                try? await Task.sleep(for:.seconds(2))
            }
        }
    }
    #if os(macOS)
    func publish(slot:Int,enabled:Bool) async throws {
        guard isAdmin,let room=down else{return}
        if enabled {
            guard outputs[slot]==nil else{return}
            let track=await LocalVideoTrack.createBufferTrack(name:L("画面\(slot)"),source:.camera,options:.init(dimensions:.h1080_169,fps:24))
            guard let first=currentPicture?(slot) else {throw NoteError(text:L("此画面暂时没有视频输入"))}
            let output=MeetingPictureOutput(track)
            outputs[slot]=output;outgoing.insert(slot)
            output.send(first)
            do {output.publication=try await room.localParticipant.publish(videoTrack:track,
                    options:VideoPublishOptions(simulcast:true,preferredCodec:.h264))
                syncTrack("publish", kind:"screen", trackKey:"slot-\(slot)", label:"画面\(slot)")}
            catch {outputs[slot]=nil;outgoing.remove(slot);throw error}
        } else if let output=outputs[slot], let publication=output.publication {
            try await room.localParticipant.unpublish(publication:publication);outputs[slot]=nil;outgoing.remove(slot)
            syncTrack("stop", kind:"screen", trackKey:"slot-\(slot)", label:"画面\(slot)")
        }
    }
    func pump(_ image:(Int)->CGImage?) {for (slot,output) in outputs {if let picture=image(slot){output.send(picture)}}}
    func attach(_ video:MeetingVideo,to slot:Int){
        detach(slot)
        let renderer=MeetingInputRenderer{[weak self] image in MainActor.assumeIsolated {guard let self,self.attached[slot]==video.id else{return};self.onPicture?(slot,video.name,image)}}
        attached[slot]=video.id;imports[slot]=(video.track,renderer);video.track.add(videoRenderer:renderer)
    }
    func detach(_ slot:Int){
        if let pair=imports.removeValue(forKey:slot){pair.0.remove(videoRenderer:pair.1)}
        attached[slot]=nil;onPicture?(slot,"",nil)
    }
    #endif
    func leave() async throws {try await action(isAdmin ? "end":"leave");await clear()}
    private func clear() async {
        generation=UUID();polling?.cancel();polling=nil
        subtitleReader?.cancel();subtitleWriter?.cancel();subtitleSocket?.cancel(with:.goingAway,reason:nil)
        subtitleReader=nil;subtitleWriter=nil;subtitleSocket=nil;liveCaption="";captionSequence = -1
        #if os(macOS)
        for slot in Array(attached.keys){detach(slot)};outputs=[:];outgoing=[]
        #endif
        forwardedTrack?.remove(audioRenderer:audioForwarder);forwardedTrack=nil;forwardedAudio=nil
        await up?.disconnect();await down?.disconnect()
        if cameraOn {await prepareCamera?(false)}
        if let ownerMixer{AudioManager.shared.mixer.micVolume=ownerMixer};ownerMixer=nil
        if let room = seat?.room { MediaTrackSync.send(["event":"disconnect","meeting_id":room]) }
        retryAfter = .distantPast; retryDelay=1; pendingCaption=nil;up=nil;down=nil;seat=nil;mic=false;cameraOn=false;videos=[];state=MeetingSnapshot();network="";invite="";audit=""
    }
    private func syncTrack(_ event:String, kind:String, trackKey:String, label:String) {
        guard let room = seat?.room else { return }
        MediaTrackSync.send(MediaTrackSync.event(event, meetingID: room, owner: seat?.id ?? "local", kind: kind, trackKey: trackKey, label: label))
    }
    func perform(_ body:@escaping () async throws -> Void) {
        guard !busy else{return};busy=true;status=""
        Task {defer{busy=false};do{try await body()}catch{status=error.localizedDescription}}
    }
}
