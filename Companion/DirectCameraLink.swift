import SwiftUI
import Network
import Security
import CryptoKit

#if canImport(UIKit)
import UIKit
#endif

final class DirectCameraLink: ObservableObject {
    let captionAudio = CaptionAudioPort()
    var onFrameReady: (() -> Void)?
    func framePermit() -> (generation: UInt64, video: Bool)? {
        queue.sync { ready && !busy ? (generation,videoEnabled) : nil }
    }
    var onQualityRequest:((Int)->Void)?
    var onFacingRequest:((String)->Void)?
    @Published var status = "USB网络 / 局域网直连未连接"
    @Published var connected = false
    private let queue = DispatchQueue(label:"screenlens.direct.tls",qos:.userInteractive)
    private var connection: NWConnection?
    private var ready = false
    private var busy = false
    private var videoEnabled = false
    private var generation: UInt64 = 0
    func videoTicket() -> UInt64? { queue.sync { ready && !busy && videoEnabled ? generation : nil } }
    func disableVideo(_ ticket: UInt64) { queue.sync { if ticket == generation { videoEnabled = false } } }
    func isReadyForFrame()->Bool { queue.sync { ready && !busy } }
    func connect(host:String,port:String,pin:String,code:String) {
        let cleaned=pin.uppercased().filter { "0123456789ABCDEF".contains($0) }
        guard let number=UInt16(port),number>0,(cleaned.count==16 || cleaned.count==64),code.count==6,code.allSatisfy(\.isNumber),!host.trimmingCharacters(in:.whitespaces).isEmpty else { status="请输入Mac地址、端口、校验码及6位配对码";return }
        queue.sync { self.captionAudio.setPeerDemand(false); self.connection?.cancel(); self.connection=nil; self.ready=false; self.busy=false; self.videoEnabled=false; self.generation &+= 1 }
        connected=false
        #if canImport(UIKit)
        let sourceName=UIDevice.current.model
        #else
        let sourceName="Direct protocol test"
        #endif
        let tls=NWProtocolTLS.Options()
        sec_protocol_options_set_min_tls_protocol_version(tls.securityProtocolOptions,.TLSv12)
        sec_protocol_options_set_verify_block(tls.securityProtocolOptions,{ _, trust, complete in
            let native=sec_trust_copy_ref(trust).takeRetainedValue()
            guard let chain=SecTrustCopyCertificateChain(native) as? [SecCertificate],let certificate=chain.first else { complete(false);return }
            let digest=SHA256.hash(data:SecCertificateCopyData(certificate) as Data).map{String(format:"%02X",$0)}.joined()
            guard String(digest.prefix(cleaned.count))==cleaned else {complete(false);return}
            var local:SecTrust?
            guard SecTrustCreateWithCertificates(certificate,SecPolicyCreateBasicX509(),&local)==errSecSuccess,let local else {complete(false);return}
            SecTrustSetAnchorCertificates(local,[certificate] as CFArray);SecTrustSetAnchorCertificatesOnly(local,true)
            complete(SecTrustEvaluateWithError(local,nil))
        },queue)
        let tcp=NWProtocolTCP.Options();tcp.noDelay=true
        let parameters=NWParameters(tls:tls,tcp:tcp); parameters.serviceClass = .interactiveVideo
        let connection=NWConnection(host:NWEndpoint.Host(host),port:NWEndpoint.Port(rawValue:number)!,using:parameters)
        queue.sync { self.connection=connection };status="正在建立加密直连…"
        connection.stateUpdateHandler={ [weak self] state in
            guard let self,self.connection === connection else{return}
            switch state {
            case .ready:
                let hello=(try? JSONSerialization.data(withJSONObject:["name":sourceName+"（直连）","token":code,"video":"h264.1","captionAudio":"pcm16.16k"])) ?? Data()
                self.sendPacket(hello,via:connection) { byte in
                    guard self.connection === connection else { return }; self.videoEnabled = byte == 7
                    let ok = byte == 1 || byte == 7
                    if ok {self.ready=true;DispatchQueue.main.async{self.connected=true;self.status="直连已配对，开启共享后发送画面"}}
                    else {connection.cancel()}
                }
            case .failed(let error):self.captionAudio.setPeerDemand(false);self.ready=false;DispatchQueue.main.async{self.connected=false;self.status="直连失败："+error.localizedDescription}
            case .cancelled:self.captionAudio.setPeerDemand(false);self.ready=false;DispatchQueue.main.async{self.connected=false}
            default:break
            }
        }
        connection.start(queue:queue)
        queue.asyncAfter(deadline:.now()+10) { [weak self] in if self?.connection === connection,self?.ready == false {connection.cancel();DispatchQueue.main.async{self?.status="直连超时，请确认USB网络或局域网地址可达"}} }
    }
    func sendFrame(_ data:Data, videoTicket:UInt64? = nil, generation:UInt64? = nil) {
        queue.async {
            guard self.ready,!self.busy,data.count<=12_000_000,let connection=self.connection else{return}
            if let generation, generation != self.generation { return }
            if let videoTicket, videoTicket != self.generation || !self.videoEnabled { return }
            self.busy=true
            self.sendPacket(self.captionAudio.pack(data),via:connection){byte in
                guard self.connection === connection else { return }
                self.busy=false
                if byte == 9 || byte == 10 {self.captionAudio.setPeerDemand(byte == 9)}
                else if byte == 8 { self.videoEnabled=false }
                else if !(1...6).contains(byte) { connection.cancel();return }
                self.onFrameReady?()
            }
        }
    }
    private func sendPacket(_ data:Data,via connection:NWConnection,done:@escaping(UInt8)->Void) {
        var length=UInt32(data.count).bigEndian
        let header=withUnsafeBytes(of:&length){Data($0)}
        connection.send(content:header+data,completion:.contentProcessed{error in
            guard error==nil else{done(0);return}
            connection.receive(minimumIncompleteLength:1,maximumLength:1){data,_,_,error in
                guard self.connection === connection else { return }
                if let byte=data?.first,(4...6).contains(byte){DispatchQueue.main.async{self.onQualityRequest?(Int(byte)-4)}}
                if let byte=data?.first,byte==2 || byte==3{DispatchQueue.main.async{self.onFacingRequest?(byte==2 ? "front" : "back")}}
                done(error == nil ? data?.first ?? 0 : 0)
            }
        })
    }
    func disconnect() {
        queue.async{self.captionAudio.setPeerDemand(false);self.connection?.cancel();self.connection=nil;self.ready=false;self.busy=false;DispatchQueue.main.async{self.connected=false;self.status="直连已断开"}}
    }
}
#if os(iOS)
struct DirectCameraControls:View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var link:DirectCameraLink
    @State private var host=""
    @State private var port=""
    @State private var pin=""
    @State private var code=""
    var body:some View {
        let _ = interfaceLocale
        
        DisclosureGroup("USB网络 / Type‑C 直连") {
            TextField("Mac USB网络或局域网IP地址",text:$host).textInputAutocapitalization(.never).autocorrectionDisabled()
            TextField("Mac接收端口",text:$port).keyboardType(.numberPad)
            TextField("Mac证书校验码",text:$pin).textInputAutocapitalization(.characters).autocorrectionDisabled()
            TextField("6位配对码",text:$code).keyboardType(.numberPad)
            HStack {Button("连接Mac") {link.connect(host:host,port:port,pin:pin,code:code)};Button("断开直连"){link.disconnect()}}
            Text(L(link.status)).font(.caption)
            Text("Mac需开启通用直连接收。此入口使用已建立的网络链路，不会自动打开系统热点，也不能仅凭一根线建立网络。").font(.caption).foregroundStyle(.secondary)
        }
    }
}

#endif
