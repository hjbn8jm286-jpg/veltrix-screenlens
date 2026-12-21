import SwiftUI
import Network
import Security
import CryptoKit

struct AndroidCameraPeer: Identifiable {
    let id:String
    let name:String
    let endpoint:NWEndpoint
}
final class AndroidReceiver: ObservableObject {
    @Published var nearbyCameras:[AndroidCameraPeer]=[]
    @Published var discoveryStatus="正在寻找安卓摄像头"
    private var browser:NWBrowser?
    func discoverCameras() {
        queue.async {
            guard self.browser == nil else{return}
            let browser=NWBrowser(for:.bonjour(type:"_screenlens-cam._tcp",domain:nil),using:.tcp)
            browser.browseResultsChangedHandler={results,_ in
                let peers=results.compactMap { result -> AndroidCameraPeer? in
                    guard case let .service(name,_,_,_)=result.endpoint else{return nil}
                    return AndroidCameraPeer(id:String(describing:result.endpoint),name:name,endpoint:result.endpoint)
                }.sorted{$0.name<$1.name}
                DispatchQueue.main.async{self.nearbyCameras=peers;self.discoveryStatus="发现 \(peers.count) 台安卓摄像头"}
            }
            browser.stateUpdateHandler={state in if case .failed(let error)=state {DispatchQueue.main.async{self.discoveryStatus=error.localizedDescription}}}
            self.browser=browser;browser.start(queue:self.queue)
        }
    }
    func requestCamera(_ peer:AndroidCameraPeer) {
        if port.isEmpty{start()}
        Task { @MainActor in
            for _ in 0..<100 where port.isEmpty{try? await Task.sleep(for:.milliseconds(100))}
            guard !port.isEmpty else{status="接收端未就绪";return}
            let payload=(try? JSONSerialization.data(withJSONObject:["port":port,"pin":fingerprint,"name":Host.current().localizedName ?? "Mac"])) ?? Data()
            let transport = queue
            let updateStatus: @MainActor @Sendable (String) -> Void = { [weak self] message in
                self?.status = message
            }
            transport.async {
                let connection=NWConnection(to:peer.endpoint,using:.tcp)
                connection.stateUpdateHandler={state in
                    if case .ready=state {
                        var length=UInt32(payload.count).bigEndian
                        let header=withUnsafeBytes(of:&length){Data($0)}
                        connection.send(content:header+payload,completion:.contentProcessed{error in
                            if let error{DispatchQueue.main.async { updateStatus(error.localizedDescription) };connection.cancel();return}
                            connection.receive(minimumIncompleteLength:1,maximumLength:1){data,_,_,_ in
                                DispatchQueue.main.async { updateStatus(data==Data([1]) ? "请求已发送到 \(peer.name)，请在手机确认并填入Mac配对码" : "手机未接受邀请，请保持配套应用在前台") }
                                connection.cancel()
                            }
                        })
                    }
                    if case .failed(let error)=state{DispatchQueue.main.async { updateStatus(error.localizedDescription) }}
                }
                connection.start(queue:transport)
                transport.asyncAfter(deadline:.now()+8){connection.cancel()}
            }
        }
    }
    @Published var status = "安卓接收尚未开启"
    @Published var port = ""
    @Published var addresses: [String] = []
    @Published var fingerprint = ""
    @Published var pairingCode = ""
    @Published var connected = false
    @Published var deviceName = "Android"
    var onFrame: ((Data)->Void)?
    var onVideoFrame: ((Data) -> Bool)?
    let captionAudio = CaptionAudioPort()
    private var captionCapable=false
    private var lastCaptionDemand=false
    private var acceptsVideo = false
    var onDisconnect: (()->Void)?
    let listeningPort:UInt16
    let slotLabel:String
    init(port:UInt16=49778,label:String="") {listeningPort=port;slotLabel=label}
    private let queue = DispatchQueue(label:"screenlens.android.tls",qos:.userInteractive)
    private var listener: NWListener?
    private var active: NWConnection?
    private var connections: [ObjectIdentifier:NWConnection] = [:]
    private var token = ""
    private var lastActivity = Date()
    private var pendingFacing:UInt8=1
    func requestQuality(_ level:Int){guard (0...2).contains(level) else{return};queue.async{self.pendingFacing=UInt8(4+level)}}
    func requestFacing(_ front:Bool){queue.async{self.pendingFacing=front ? 2 : 3}}
    private func watchdog() {
        guard listener != nil else { return }
        if let active, Date().timeIntervalSince(lastActivity)>15 { active.cancel() }
        queue.asyncAfter(deadline:.now()+5) { [weak self] in self?.watchdog() }
    }
    private var attempts: [Date] = []
    func start() {
        guard listener == nil else { return }
        addresses=LocalNetworkAddresses.ipv4()
        status = "正在准备安卓安全连接…"
        queue.async {
            guard self.listener==nil else{return}
            do {
                let (identity,certificate) = try Self.identity()
                guard let securityIdentity = sec_identity_create(identity) else { throw NoteError(text:"无法载入本机TLS身份") }
                let tls = NWProtocolTLS.Options()
                sec_protocol_options_set_local_identity(tls.securityProtocolOptions,securityIdentity)
                sec_protocol_options_set_min_tls_protocol_version(tls.securityProtocolOptions,.TLSv12)
                let tcp=NWProtocolTCP.Options();tcp.noDelay=true
                let parameters = NWParameters(tls:tls,tcp:tcp);parameters.serviceClass = .interactiveVideo
                let listener = try NWListener(using:parameters,on:NWEndpoint.Port(rawValue:self.listeningPort)!)
                self.token = try Self.stablePairingCode(port:self.listeningPort)
                let digest = SHA256.hash(data:certificate).map { String(format:"%02X",$0) }.joined()
                listener.service = NWListener.Service(name:"ScreenLens · "+(Host.current().localizedName ?? "Mac")+(self.slotLabel.isEmpty ? "" : " · "+self.slotLabel),type:"_screenlens._tcp")
                listener.stateUpdateHandler = { state in
                    DispatchQueue.main.async {
                        switch state {
                        case .ready: self.port = String(listener.port?.rawValue ?? 0); self.pairingCode = self.token; self.fingerprint = String(digest.prefix(16)); self.status = "等待安卓连接，核对校验码后输入配对码"
                        case .failed(let error): self.status = error.localizedDescription
                        default: break
                        }
                    }
                }
                listener.newConnectionHandler = { connection in self.accept(connection) }
                self.listener = listener; listener.start(queue:self.queue); self.watchdog()
            } catch { DispatchQueue.main.async { self.status = error.localizedDescription } }
        }
    }
    private static let credentialsLock=NSLock()
    private static func stablePairingCode(reset:Bool=false,port:UInt16) throws -> String {
        credentialsLock.lock();defer{credentialsLock.unlock()}
        let folder=FileManager.default.urls(for:.applicationSupportDirectory,in:.userDomainMask)[0].appendingPathComponent("ClassroomLens/AndroidTLS")
        try FileManager.default.createDirectory(at:folder,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
        let file=folder.appendingPathComponent(port==49778 ? "pairing-code" : "pairing-code-\(port)")
        if !reset,let value=try? String(contentsOf:file,encoding:.utf8),value.count==6,value.allSatisfy({"0123456789".contains($0)}) {return value}
        var random:UInt32=0
        guard SecRandomCopyBytes(kSecRandomDefault,MemoryLayout.size(ofValue:random),&random)==errSecSuccess else{throw NoteError(text:"配对码生成失败")}
        let value=String(format:"%06u",random%1_000_000)
        try Data(value.utf8).write(to:file,options:.atomic)
        try FileManager.default.setAttributes([.posixPermissions:0o600],ofItemAtPath:file.path)
        return value
    }
    func resetPairingCode() {
        queue.async {
            do {let value=try Self.stablePairingCode(reset:true,port:self.listeningPort);self.token=value;self.active?.cancel();DispatchQueue.main.async{self.pairingCode=value;self.status="配对码已重置，请在发射端重新填写"}}
            catch{DispatchQueue.main.async{self.status=error.localizedDescription}}
        }
    }
    func configureUSB() {
        if port.isEmpty { start() }
        Task { @MainActor in
            for _ in 0..<100 where port.isEmpty { try? await Task.sleep(for:.milliseconds(100)) }
            guard !port.isEmpty else { status="接收端尚未启动，请稍后重试";return }
            let targetPort=port
            let localPort = String(49777 - (Int(listeningPort) - 49778))
            status="正在检查USB调试授权…"
            let transport = queue
            let updateStatus: @MainActor @Sendable (String) -> Void = { [weak self] message in
                self?.status = message
            }
            transport.async {
                let candidates=[FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Android/sdk/platform-tools/adb").path,"/opt/homebrew/bin/adb","/usr/local/bin/adb"]
                guard let adb=candidates.first(where:{FileManager.default.isExecutableFile(atPath:$0)}) else {DispatchQueue.main.async { updateStatus("未安装Android平台工具，可改用USB网络IP直连") };return}
                func run(_ args:[String]) throws -> String {
                    let p=Process();p.executableURL=URL(fileURLWithPath:adb);p.arguments=args
                    let pipe=Pipe();p.standardOutput=pipe;p.standardError=pipe;try p.run()
                    let data=pipe.fileHandleForReading.readDataToEndOfFile();p.waitUntilExit()
                    let text=String(data:data,encoding:.utf8) ?? ""
                    guard p.terminationStatus==0 else {throw NoteError(text:text)};return text
                }
                do {
                    let listing=try run(["devices"])
                    let devices=listing.components(separatedBy:.newlines).map{$0.split(whereSeparator:{$0.isWhitespace}).map(String.init)}.filter{$0.count>=2 && $0[1]=="device"}
                    guard devices.count==1 else {DispatchQueue.main.async { updateStatus(listing.contains("unauthorized") ? "请解锁安卓手机，在手机确认允许这台Mac进行USB调试后重试" : "请连接且仅保留一台已授权的安卓设备") };return}
                    _ = try run(["-s",devices[0][0],"reverse","tcp:"+localPort,"tcp:"+targetPort])
                    DispatchQueue.main.async { updateStatus("USB转发已就绪：在安卓应用点击USB直连，地址127.0.0.1、端口\(localPort)，使用本页校验码及配对码") }
                } catch {DispatchQueue.main.async { updateStatus("USB配置失败："+error.localizedDescription) }}
            }
        }
    }
    func stop() {
        queue.async {
            self.listener?.cancel(); self.listener = nil
            self.connections.values.forEach { $0.cancel() }; self.connections = [:]; self.active = nil
            DispatchQueue.main.async { self.connected = false; self.port = ""; self.pairingCode = ""; self.status = "安卓接收已关闭"; self.onDisconnect?() }
        }
    }
    private func accept(_ connection: NWConnection) {
        attempts.removeAll { Date().timeIntervalSince($0)>60 }
        guard attempts.count < 10, active == nil else { connection.cancel(); return }
        attempts.append(Date()); let id = ObjectIdentifier(connection); connections[id] = connection
        connection.stateUpdateHandler = { state in
            if case .failed = state { self.remove(connection) }
            if case .cancelled = state { self.remove(connection) }
        }
        connection.start(queue:queue)
        queue.asyncAfter(deadline:.now()+8) { if self.active !== connection { connection.cancel() } }
        readPacket(connection,limit:1024) { data in
            guard let value = try? JSONSerialization.jsonObject(with:data) as? [String:String], value["token"] == self.token else { connection.cancel(); return }
            guard self.active == nil else { connection.cancel(); return }
            self.acceptsVideo = value["video"] == "h264.1" && self.onVideoFrame != nil
            self.captionCapable = value["captionAudio"] == "pcm16.16k"; self.lastCaptionDemand=false; self.active = connection; self.lastActivity = Date()
            let name = String((value["name"] ?? "Android").prefix(80))
            DispatchQueue.main.async { self.connected = true; self.deviceName = name; self.status = "已配对："+name }
            connection.send(content:Data([self.acceptsVideo ? 7 : 1]),completion:.contentProcessed { error in if error == nil { self.readFrame(connection) } else { connection.cancel() } })
        }
    }
    private func remove(_ connection:NWConnection) {
        connections.removeValue(forKey:ObjectIdentifier(connection))
        if active === connection { active = nil; DispatchQueue.main.async { self.connected = false; self.status = "安卓已断开"; self.onDisconnect?() } }
    }
    private func readFrame(_ connection:NWConnection) {
        readPacket(connection,limit:12_000_000) { data in
            self.lastActivity = Date()
            guard self.active === connection else { connection.cancel(); return }
            var acknowledgement = self.pendingFacing
            guard let data=self.captionAudio.unpack(data) else {connection.cancel();return}
            if self.acceptsVideo && data.starts(with: "SLV1".utf8) {
                if self.onVideoFrame?(data) != true { self.acceptsVideo = false; acknowledgement = 8 }
            } else { self.onFrame?(data) }
            if acknowledgement != 8 { self.pendingFacing = 1 }
            let demand=self.captionAudio.requested
            if self.captionCapable && acknowledgement == 1 && demand != self.lastCaptionDemand {
                self.lastCaptionDemand=demand
                acknowledgement=demand ? 9 : 10
            }
            connection.send(content:Data([acknowledgement]),completion:.contentProcessed { error in if error == nil { self.readFrame(connection) } else { connection.cancel() } })
        }
    }
    private func readPacket(_ connection:NWConnection,limit:Int,done:@escaping(Data)->Void) {
        readExactly(connection,count:4) { header in
            let length = header.reduce(0) { ($0<<8)|Int($1) }
            guard length > 0, length <= limit else { connection.cancel(); return }
            self.readExactly(connection,count:length,done:done)
        }
    }
    private func readExactly(_ connection:NWConnection,count:Int,done:@escaping(Data)->Void){readBody(connection,buffer:FramePacketBuffer(expected:count),done:done)}
    private func readBody(_ connection:NWConnection,buffer:FramePacketBuffer,done:@escaping(Data)->Void){
        let remaining = buffer.expected - buffer.data.count
        connection.receive(minimumIncompleteLength:min(32_768, remaining),maximumLength:remaining){data,_,complete,error in
            guard error==nil,let data,!data.isEmpty,buffer.append(data) else{connection.cancel();return}
            if buffer.data.count==buffer.expected{done(buffer.data)}else if complete{connection.cancel()}else{self.readBody(connection,buffer:buffer,done:done)}
        }
    }
    private static func identity() throws -> (SecIdentity,Data) {
        credentialsLock.lock();defer{credentialsLock.unlock()}
        let directory = FileManager.default.urls(for:.applicationSupportDirectory,in:.userDomainMask)[0].appendingPathComponent("ClassroomLens/AndroidTLS")
        try FileManager.default.createDirectory(at:directory,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
        let p12 = directory.appendingPathComponent("identity.p12"), passwordFile = directory.appendingPathComponent("password")
        if !FileManager.default.fileExists(atPath:p12.path) {
            let password = UUID().uuidString+UUID().uuidString
            try Data(password.utf8).write(to:passwordFile,options:.atomic); try FileManager.default.setAttributes([.posixPermissions:0o600],ofItemAtPath:passwordFile.path)
            func run(_ args:[String]) throws {
                let p = Process(); p.executableURL = URL(fileURLWithPath:"/usr/bin/openssl"); p.arguments = args; p.standardError = FileHandle.nullDevice; p.standardOutput = FileHandle.nullDevice
                try p.run(); p.waitUntilExit(); guard p.terminationStatus == 0 else { throw NoteError(text:"TLS证书生成失败") }
            }
            let key = directory.appendingPathComponent("key.pem"), cert = directory.appendingPathComponent("cert.pem")
            defer { try? FileManager.default.removeItem(at:key) }
            try run(["req","-x509","-newkey","rsa:2048","-nodes","-keyout",key.path,"-out",cert.path,"-days","3650","-subj","/CN=ScreenLens Local"])
            try run(["pkcs12","-export","-inkey",key.path,"-in",cert.path,"-out",p12.path,"-passout","file:"+passwordFile.path])
            try FileManager.default.setAttributes([.posixPermissions:0o600],ofItemAtPath:p12.path)
        }
        var options: [CFString:Any] = [kSecImportExportPassphrase:try String(contentsOf:passwordFile,encoding:.utf8)]
        if #available(macOS 15,*) { options[kSecImportToMemoryOnly] = true }
        var items: CFArray?
        let result = SecPKCS12Import(try Data(contentsOf:p12) as CFData,options as CFDictionary,&items)
        guard result == errSecSuccess, let entry = (items as? [[CFString:Any]])?.first, let identity = entry[kSecImportItemIdentity] else { throw NoteError(text:"TLS身份加载失败：\(result)") }
        let typed = identity as! SecIdentity
        var certificate: SecCertificate?
        guard SecIdentityCopyCertificate(typed,&certificate) == errSecSuccess, let certificate else { throw NoteError(text:"TLS证书读取失败") }
        return (typed,SecCertificateCopyData(certificate) as Data)
    }
}
struct AndroidControls: View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var receiver:AndroidReceiver
    var body:some View {
        let _ = interfaceLocale
        
        VStack(alignment:.leading) {
            Text(L(receiver.discoveryStatus)).font(.caption)
            Button("发现安卓 / vivo 相机"){receiver.discoverCameras()}
            ForEach(receiver.nearbyCameras){peer in Button(L("连接：")+peer.name){receiver.requestCamera(peer)}}
            Button("配置 Android Type-C / USB 调试直连") { receiver.configureUSB() }
            HStack { Button("开启通用直连接收（Android / iOS）") { receiver.start() }; Button("关闭通用接收") { receiver.stop() }; Button("重置配对码") { receiver.resetPairingCode() } }
            Text(L(receiver.status)).font(.caption)
            if !receiver.port.isEmpty {
                Text(L("Mac可用IP：")+receiver.addresses.joined(separator:" · ")).font(.caption).textSelection(.enabled)
                Text(L("端口 \(receiver.port) · 校验码 \(receiver.fingerprint) · 配对码 \(receiver.pairingCode)")).font(.system(.caption,design:.monospaced)).textSelection(.enabled)
                Text("在安卓发射端选择此Mac，核对校验码并输入配对码；不要接受不同的校验码。").font(.caption).foregroundStyle(.secondary)
            }
        }
    }
}
