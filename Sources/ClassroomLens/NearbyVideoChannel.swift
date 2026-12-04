import CryptoKit
import Foundation
import Network
import Security

/// Used only after approval on an encrypted MCSession. The random, per-connection PSK
/// travels inside that session; Bonjour advertises only the unrelated service name.
final class NearbyVideoChannel {
    struct Offer: Codable {
        let service: UUID
        let key: Data
        init() {
            service = UUID()
            key = SymmetricKey(size:.bits256).withUnsafeBytes { Data($0) }
        }
    }

    static let serviceType = "_lens-video._tcp"
    private static let limit = 12_000_000
    private let queue: DispatchQueue
    private var listener: NWListener?
    private var candidates: [ObjectIdentifier:NWConnection] = [:]
    private var inbound: NWConnection?
    private var outbound: NWConnection?
    private var connected = false
    var available: Bool { connected }
    var onOffer: ((Offer) -> Void)?
    var decode: ((Data) -> Bool)?
    var onReady: (() -> Void)?
    var onAck: ((Bool) -> Void)?
    var onLost: (() -> Void)?

    init(queue: DispatchQueue) { self.queue = queue }

    private func parameters(_ offer:Offer) -> NWParameters {
        let tls = NWProtocolTLS.Options()
        let options = tls.securityProtocolOptions
        sec_protocol_options_set_min_tls_protocol_version(options,.TLSv12)
        sec_protocol_options_set_max_tls_protocol_version(options,.TLSv12)
        sec_protocol_options_append_tls_ciphersuite(options,tls_ciphersuite_t(rawValue:UInt16(TLS_PSK_WITH_AES_128_GCM_SHA256))!)
        let secret = offer.key.withUnsafeBytes { DispatchData(bytes:$0) }
        let identity = Data(offer.service.uuidString.utf8).withUnsafeBytes { DispatchData(bytes:$0) }
        sec_protocol_options_add_pre_shared_key(options,secret as __DispatchData,identity as __DispatchData)
        let tcp = NWProtocolTCP.Options()
        tcp.noDelay = true
        tcp.connectionTimeout = 3
        let result=NWParameters(tls:tls,tcp:tcp)
        result.serviceClass = .interactiveVideo
        return result
    }

    func offer() {
        guard listener == nil, inbound == nil else {return}
        let offer = Offer()
        guard let listener = try? NWListener(using:parameters(offer)) else {return}
        self.listener=listener
        listener.service=NWListener.Service(name:offer.service.uuidString,type:Self.serviceType)
        listener.newConnectionHandler={ [weak self,weak listener] client in
            guard let self, let listener, self.listener === listener, inbound == nil, candidates.count<3 else {client.cancel();return}
            let id=ObjectIdentifier(client)
            candidates[id]=client
            client.stateUpdateHandler={ [weak self, weak client] state in
                guard let self, let client else {return}
                switch state {
                case .ready:
                    guard self.listener === listener, inbound == nil, candidates.removeValue(forKey:id) != nil else {client.cancel();return}
                    inbound=client
                    self.listener=nil;listener.cancel()
                    for other in candidates.values {other.cancel()};candidates.removeAll()
                    receiveHeader(client)
                case .failed, .cancelled:
                    candidates[id]=nil
                    if inbound === client { inbound=nil }
                    client.cancel()
                default: break
                }
            }
            client.start(queue:queue)
            queue.asyncAfter(deadline:.now()+4) { [weak self] in self?.candidates.removeValue(forKey:id)?.cancel() }
        }
        listener.stateUpdateHandler={ [weak self,weak listener] state in
            guard let self, let listener, self.listener === listener else {return}
            switch state {
            case .ready: onOffer?(offer)
            case .failed: self.listener=nil;listener.cancel()
            default:break
            }
        }
        listener.start(queue:queue)
        queue.asyncAfter(deadline:.now()+8) { [weak self,weak listener] in
            guard let self,let listener,self.listener === listener else{return}
            self.listener=nil;listener.cancel()
        }
    }

    func connect(_ offer: Offer) {
        guard outbound == nil, offer.key.count == 32 else{return}
        let endpoint = NWEndpoint.service(name:offer.service.uuidString,type:Self.serviceType,domain:"local.",interface:nil)
        let client = NWConnection(to:endpoint,using:parameters(offer))
        outbound=client
        client.stateUpdateHandler={ [weak self,weak client] state in
            guard let self, let client, outbound === client else {return}
            switch state {
            case .ready:
                connected=true;receiveAck(client);onReady?()
            case .failed, .cancelled: closeOutbound(client)
            default:break
            }
        }
        client.start(queue:queue)
        queue.asyncAfter(deadline:.now()+4) { [weak self,weak client] in
            guard let self,let client, outbound === client,!connected else{return}
            closeOutbound(client)
        }
    }

    func send(_ packet:Data) -> Bool {
        guard connected, let client=outbound, !packet.isEmpty,packet.count<=Self.limit else{return false}
        var size=UInt32(packet.count).bigEndian
        let header=withUnsafeBytes(of:&size){Data($0)}
        // Batch the length and payload in one TCP write without concatenating large frames.
        client.batch {
            client.send(content:header,completion:.idempotent)
            client.send(content:packet,completion:.contentProcessed{ [weak self,weak client] error in
                if error != nil,let client { self?.closeOutbound(client) }
            })
        }
        return true
    }

    private func receiveHeader(_ client:NWConnection) {
        client.receive(minimumIncompleteLength:4,maximumLength:4) { [weak self] header,_,_,_ in
            guard let self, self.inbound === client else{return}
            guard let header,header.count==4 else{client.cancel();return}
            let size=header.reduce(0){($0<<8)|Int($1)}
            guard (1...Self.limit).contains(size) else {client.cancel();return}
            client.receive(minimumIncompleteLength:size,maximumLength:size) { [weak self] frame,_,_,_ in
                guard let self,inbound === client else{return}
                guard let frame,frame.count==size else {client.cancel();return}
                let accepted=decode?(frame) == true
                client.send(content:Data([accepted ? 1 : 0]),completion:.contentProcessed{error in if error != nil {client.cancel()}})
                receiveHeader(client)
            }
        }
    }

    private func receiveAck(_ client:NWConnection) {
        client.receive(minimumIncompleteLength:1,maximumLength:1){ [weak self] data,_,_,_ in
            guard let self,outbound === client else{return}
            guard let byte=data?.first,byte<=1 else{closeOutbound(client);return}
            onAck?(byte==1)
            receiveAck(client)
        }
    }

    func abandonOutbound() { if let outbound { closeOutbound(outbound) } }
    private func closeOutbound(_ client:NWConnection) {
        guard outbound === client else{return}
        outbound=nil;connected=false;client.cancel();onLost?()
    }
    func stop() {
        let outgoing=outbound, incoming=inbound
        outbound=nil;inbound=nil;connected=false
        listener?.cancel();listener=nil;outgoing?.cancel();incoming?.cancel()
        for client in candidates.values {client.cancel()};candidates.removeAll()
    }
}
