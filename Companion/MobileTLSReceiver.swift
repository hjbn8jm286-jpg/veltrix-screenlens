import Foundation
import SwiftUI
import Combine
import Network
import Security
import CryptoKit
import UIKit

/// Native iOS TLS identity, generated on the device and kept in its keychain.
enum MobileTLSIdentity {
    private static let lock=NSLock()
    private static let label="ScreenLens.MobileTLS.v1"
    private static func der(_ tag:UInt8,_ body:Data)->Data {
        var length=Data();if body.count<128{length.append(UInt8(body.count))}else{var number=body.count;var bytes=[UInt8]();while number>0{bytes.insert(UInt8(number&255),at:0);number >>= 8};length.append(UInt8(0x80|bytes.count));length.append(contentsOf:bytes)}
        return Data([tag])+length+body
    }
    private static func sequence(_ values:[Data])->Data{der(0x30,values.reduce(Data(),+))}
    private static func oid(_ bytes:[UInt8])->Data{der(0x06,Data(bytes))}
    private static func identity()->SecIdentity?{var result:CFTypeRef?;let query:[String:Any]=[kSecClass as String:kSecClassIdentity,kSecAttrLabel as String:label,kSecReturnRef as String:true,kSecMatchLimit as String:kSecMatchLimitOne];guard SecItemCopyMatching(query as CFDictionary,&result)==errSecSuccess,let result else{return nil};return (result as! SecIdentity)}
    static func load()throws->(SecIdentity,Data){
        lock.lock();defer{lock.unlock()}
        if let existing=identity(){var certificate:SecCertificate?;if SecIdentityCopyCertificate(existing,&certificate)==errSecSuccess,let certificate{return(existing,SecCertificateCopyData(certificate) as Data)}}
        let tag=Data(label.utf8);var keyRef:CFTypeRef?
        let query:[String:Any]=[kSecClass as String:kSecClassKey,kSecAttrApplicationTag as String:tag,kSecAttrKeyType as String:kSecAttrKeyTypeECSECPrimeRandom,kSecReturnRef as String:true]
        let key:SecKey
        if SecItemCopyMatching(query as CFDictionary,&keyRef)==errSecSuccess,let keyRef{key=keyRef as! SecKey}else{var error:Unmanaged<CFError>?;guard let created=SecKeyCreateRandomKey([kSecAttrKeyType as String:kSecAttrKeyTypeECSECPrimeRandom,kSecAttrKeySizeInBits as String:256,kSecPrivateKeyAttrs as String:[kSecAttrIsPermanent as String:true,kSecAttrApplicationTag as String:tag,kSecAttrLabel as String:label,kSecAttrAccessible as String:kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]] as CFDictionary,&error) else{if let error{throw error.takeRetainedValue()};throw NoteError(text:"无法生成本机TLS密钥")};key=created}
        guard let publicKey=SecKeyCopyPublicKey(key),let publicData=SecKeyCopyExternalRepresentation(publicKey,nil) as Data? else{throw NoteError(text:"无法读取TLS公钥")}
        let signatureAlgorithm=sequence([oid([0x2a,0x86,0x48,0xce,0x3d,0x04,0x03,0x02])])
        let name=sequence([der(0x31,sequence([oid([0x55,0x04,0x03]),der(0x0c,Data("ScreenLens Mobile".utf8))]))])
        let formatter=DateFormatter();formatter.locale=Locale(identifier:"en_US_POSIX");formatter.timeZone=TimeZone(secondsFromGMT:0);formatter.dateFormat="yyyyMMddHHmmss'Z'"
        let validity=sequence([der(0x18,Data(formatter.string(from:Date().addingTimeInterval(-86400)).utf8)),der(0x18,Data(formatter.string(from:Date().addingTimeInterval(5*365*86400)).utf8))])
        let publicInfo=sequence([sequence([oid([0x2a,0x86,0x48,0xce,0x3d,0x02,0x01]),oid([0x2a,0x86,0x48,0xce,0x3d,0x03,0x01,0x07])]),der(0x03,Data([0])+publicData)])
        var serial=Data(count:16);let randomStatus=serial.withUnsafeMutableBytes{SecRandomCopyBytes(kSecRandomDefault,16,$0.baseAddress!)};guard randomStatus==errSecSuccess else{throw NoteError(text:"TLS随机序列号生成失败")};serial[0] &= 0x7f
        let extensions=der(0xa3,sequence([sequence([oid([0x55,0x1d,0x13]),der(0x01,Data([0xff])),der(0x04,sequence([]))]),sequence([oid([0x55,0x1d,0x25]),der(0x04,sequence([oid([0x2b,0x06,0x01,0x05,0x05,0x07,0x03,0x01])]))])]))
        let body=sequence([der(0xa0,der(0x02,Data([2]))),der(0x02,serial),signatureAlgorithm,name,validity,name,publicInfo,extensions])
        var error:Unmanaged<CFError>?;guard let signature=SecKeyCreateSignature(key,.ecdsaSignatureMessageX962SHA256,body as CFData,&error) as Data? else{throw NoteError(text:"TLS证书签名失败")}
        let encoded=sequence([body,signatureAlgorithm,der(0x03,Data([0])+signature)])
        guard let certificate=SecCertificateCreateWithData(nil,encoded as CFData) else{throw NoteError(text:"TLS证书编码无效")}
        let add:[String:Any]=[kSecClass as String:kSecClassCertificate,kSecValueRef as String:certificate,kSecAttrLabel as String:label];let status=SecItemAdd(add as CFDictionary,nil)
        guard status==errSecSuccess || status==errSecDuplicateItem,let identity=identity() else{throw NoteError(text:"无法建立本机TLS身份：\(status)")}
        return(identity,encoded)
    }
}
final class MobileTLSReceiver:ObservableObject {
    @Published var status="通用接收尚未开启"
    @Published var port=""
    @Published var pin=""
    @Published var code=""
    @Published var connected=false
    @Published var deviceName=""
    var onVideoFrame: ((Data) -> Bool)?
    let captionAudio = CaptionAudioPort()
    private var captionCapable=false
    private var lastCaptionDemand=false
    private var acceptsVideo = false
    var onFrame:((Data)->Void)?
    var onDisconnect:(()->Void)?
    private let queue=DispatchQueue(label:"screenlens.mobile.tls",qos:.userInteractive)
    private var listener:NWListener?
    private var clients:[ObjectIdentifier:NWConnection]=[:]
    private var active:NWConnection?
    private var failedPairings=0
    private var blockedUntil=Date.distantPast
    private var pendingCommand:UInt8=1
    func requestFacing(_ front:Bool){queue.async{self.pendingCommand=front ? 2:3}}
    func requestQuality(_ level:Int){guard (0...2).contains(level) else{return};queue.async{self.pendingCommand=UInt8(4+level)}}
    private var token=""
    private var lastActivity=Date()
    private let channel:String
    init(channel:String="画面1"){self.channel=channel}
    func start(){queue.async{guard self.listener==nil else{return};do{let (identity,certificate)=try MobileTLSIdentity.load();guard let native=sec_identity_create(identity) else{throw NoteError(text:"无法读取本机TLS身份")};let tls=NWProtocolTLS.Options();sec_protocol_options_set_local_identity(tls.securityProtocolOptions,native);sec_protocol_options_set_min_tls_protocol_version(tls.securityProtocolOptions,.TLSv12);let tcp=NWProtocolTCP.Options();tcp.noDelay=true;let parameters=NWParameters(tls:tls,tcp:tcp);parameters.serviceClass = .interactiveVideo;let listener=try NWListener(using:parameters,on:.any)
        let key="mobile.pairing."+self.channel;let defaults=UserDefaults.standard
        if let token=defaults.string(forKey:key),token.count==6{self.token=token}else{var random:UInt32=0;guard SecRandomCopyBytes(kSecRandomDefault,4,&random)==errSecSuccess else{throw NoteError(text:"随机配对码生成失败")};self.token=String(format:"%06u",random%1_000_000);defaults.set(self.token,forKey:key)}
        let pin=SHA256.hash(data:certificate).map{String(format:"%02X",$0)}.joined()
        listener.service=NWListener.Service(name:"ScreenLens · "+UIDevice.current.model+" · "+self.channel,type:"_screenlens._tcp")
        listener.stateUpdateHandler={state in DispatchQueue.main.async{switch state{case .ready:self.port=String(listener.port?.rawValue ?? 0);self.pin=String(pin.prefix(16));self.code=self.token;self.status="等待连接，请核对校验码和配对码";case .failed(let error):self.status=error.localizedDescription;default:break}}};listener.newConnectionHandler={self.accept($0)};self.listener=listener;listener.start(queue:self.queue);self.watchdog()
    }catch{DispatchQueue.main.async{self.status=error.localizedDescription}}}}
    func stop(){queue.async{self.listener?.cancel();self.listener=nil;for client in self.clients.values{client.cancel()};self.clients=[:];self.active=nil;DispatchQueue.main.async{self.connected=false;self.port="";self.status="通用接收已关闭";self.onDisconnect?()}}}
    private func watchdog(){queue.asyncAfter(deadline:.now()+5){guard self.listener != nil else{return};if self.active != nil,Date().timeIntervalSince(self.lastActivity)>15{self.active?.cancel()};self.watchdog()}}
    private func accept(_ connection:NWConnection){guard clients.count<8,Date()>=blockedUntil else{connection.cancel();return};clients[ObjectIdentifier(connection)]=connection;connection.stateUpdateHandler={state in if case .failed=state{self.remove(connection)};if case .cancelled=state{self.remove(connection)}};connection.start(queue:queue);queue.asyncAfter(deadline:.now()+8){if self.active !== connection{connection.cancel()}};packet(connection,limit:1024){data in guard let hello=(try? JSONSerialization.jsonObject(with:data)) as? [String:String],hello["token"]==self.token,self.active==nil else{self.failedPairings += 1;if self.failedPairings>=5{self.blockedUntil=Date().addingTimeInterval(60);self.failedPairings=0};connection.cancel();return};self.failedPairings=0;self.acceptsVideo = hello["video"] == "h264.1" && self.onVideoFrame != nil;self.captionCapable = hello["captionAudio"] == "pcm16.16k"; self.lastCaptionDemand=false; self.active=connection;self.lastActivity=Date();DispatchQueue.main.async{self.deviceName=String((hello["name"] ?? "移动设备").prefix(80));self.connected=true;self.status="已配对："+self.deviceName};connection.send(content:Data([self.acceptsVideo ? 7 : 1]),completion:.contentProcessed{error in if error==nil{self.frame(connection)}else{connection.cancel()}})}}
    private func remove(_ connection:NWConnection){clients.removeValue(forKey:ObjectIdentifier(connection));if active === connection{active=nil;DispatchQueue.main.async{self.connected=false;self.status="设备已断开";self.onDisconnect?()}}}
    private func frame(_ connection: NWConnection) {
        packet(connection, limit: 12_000_000) { data in
            guard self.active === connection else { return }
            self.lastActivity = Date()
            var command = self.pendingCommand
            guard let data=self.captionAudio.unpack(data) else {connection.cancel();return}
            if self.acceptsVideo && data.starts(with: "SLV1".utf8) {
                if self.onVideoFrame?(data) != true { self.acceptsVideo = false; command = 8 }
            } else { self.onFrame?(data) }
            if command != 8 { self.pendingCommand = 1 }
            let demand=self.captionAudio.requested
            if self.captionCapable && command == 1 && demand != self.lastCaptionDemand {
                self.lastCaptionDemand=demand
                command=demand ? 9 : 10
            }
            connection.send(content:Data([command]), completion: .contentProcessed { error in
                if error == nil { self.frame(connection) } else { connection.cancel() }
            })
        }
    }
    private func packet(_ connection:NWConnection,limit:Int,done:@escaping(Data)->Void){read(connection,count:4,partial:Data()){header in let bytes=[UInt8](header);let count=Int(UInt32(bytes[0])<<24|UInt32(bytes[1])<<16|UInt32(bytes[2])<<8|UInt32(bytes[3]));guard count>0,count<=limit else{connection.cancel();return};self.read(connection,count:count,partial:Data(),done:done)}}
    private func read(_ connection:NWConnection,count:Int,partial:Data,done:@escaping(Data)->Void){readBody(connection,buffer:FramePacketBuffer(expected:count),done:done)}
    private func readBody(_ connection:NWConnection,buffer:FramePacketBuffer,done:@escaping(Data)->Void){let remaining=buffer.expected-buffer.data.count;connection.receive(minimumIncompleteLength:min(32_768,remaining),maximumLength:remaining){data,_,complete,error in guard error==nil,let data,!data.isEmpty,buffer.append(data) else{connection.cancel();return};if buffer.data.count==buffer.expected{done(buffer.data)}else if complete{connection.cancel()}else{self.readBody(connection,buffer:buffer,done:done)}}}

}
struct MobileTLSControls:View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var receiver:MobileTLSReceiver
    var body:some View{
        let _ = interfaceLocale
        VStack(alignment:.leading,spacing:8){HStack{Button("开启安卓 / USB网络接收"){receiver.start()};Button("关闭"){receiver.stop()}};Text(L(receiver.status)).font(.caption);if receiver.connected{HStack{Button("前置"){receiver.requestFacing(true)};Button("后置"){receiver.requestFacing(false)};Menu("源画质"){Button("720p"){receiver.requestQuality(0)};Button("1080p"){receiver.requestQuality(1)};Button("4K"){receiver.requestQuality(2)}}}};if !receiver.port.isEmpty{Text(L("端口：")+receiver.port+L("\n证书校验码：")+receiver.pin+L("\n配对码：")+receiver.code).font(.system(.caption,design:.monospaced)).textSelection(.enabled);Text("安卓在同一网络中点发现设备，选择此iPad/iPhone，核对证书码并输入配对码。USB网络可用时沿用同一安全通道。").font(.caption)}}}
}
