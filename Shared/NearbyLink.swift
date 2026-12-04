import Foundation
import MultipeerConnectivity
import Combine
#if canImport(UIKit)
import UIKit
#endif

/// The second frame may overlap a healthy round trip. Under contention the sender
/// returns to one outstanding frame until a prompt acknowledgement is observed.
struct VideoSendWindow {
    private var sent: [TimeInterval] = []
    private var lastRTT: TimeInterval?
    var empty: Bool { sent.isEmpty }
    var oldest:TimeInterval? {sent.first}
    func hasSlot(overlap: Bool) -> Bool { sent.count < (overlap ? 2 : 1) }
    func hasCapacity(at now: TimeInterval, overlap: Bool) -> Bool {
        guard let first=sent.first else { return true }
        return overlap && sent.count == 1 && (lastRTT ?? 1) < 0.045 && now-first < 0.032
    }
    mutating func record(at now: TimeInterval) {sent.append(now)}
    mutating func acknowledge(at now: TimeInterval) {
        guard !sent.isEmpty else {return}
        lastRTT=now-sent.removeFirst()
    }
}

final class NearbyLink: NSObject, ObservableObject, MCSessionDelegate, MCNearbyServiceAdvertiserDelegate, MCNearbyServiceBrowserDelegate {
    @Published var peers: [MCPeerID] = []
    @Published var connected: [MCPeerID] = []
    @Published var status = "尚未开启附近设备"
    @Published var invitation: String?
    let captionAudio = CaptionAudioPort()
    var onFrame: ((Data) -> Void)?
    var onVideoFrame: ((Data) -> Bool)?
    var onFrameReady: (() -> Void)?
    func framePermit() -> (generation: UInt64, video: Bool)? {
        sendQueue.sync {
            guard !session.connectedPeers.isEmpty, !awaitingAck, !switchPending,
                  window.hasCapacity(at:ProcessInfo.processInfo.systemUptime,overlap:overlap && videoPeer != nil) else { return nil }
            return (videoGeneration, videoPeer != nil)
        }
    }
    private var requestedLAN=false
    private var usingLAN=false
    private var hasLANCapability=false
    private var switchPending: Bool { lane.available && !usingLAN && !window.empty }
    var usesLocalVideoChannel: Bool {sendQueue.sync { usingLAN }}
    private var watchdog:DispatchSourceTimer?
    private lazy var lane: NearbyVideoChannel = {
        let channel=NearbyVideoChannel(queue:sendQueue)
        channel.onOffer={ [weak self] offer in
            guard let self, let peer=session.connectedPeers.first, let json=try? JSONEncoder().encode(offer) else{return}
            try? session.send(Data("SLOFFER1".utf8)+json,toPeers:[peer],with:.reliable)
        }
        channel.decode={ [weak self] packet in
            guard let self, let video=captionAudio.unpack(packet) else { return false }
            return onVideoFrame?(video) == true
        }
        channel.onReady={ [weak self] in self?.onFrameReady?() }
        channel.onAck={ [weak self] accepted in
            guard let self,usingLAN else{return}
            if accepted {window.acknowledge(at:ProcessInfo.processInfo.systemUptime);onFrameReady?()}
            else {lane.abandonOutbound()}
        }
        channel.onLost={ [weak self] in
            guard let self,usingLAN else{return}
            usingLAN=false;window=VideoSendWindow();videoGeneration &+= 1
            watchdog?.cancel();watchdog=nil;onFrameReady?()
        }
        return channel
    }()
    private func startWatchdog() {
        let timer=DispatchSource.makeTimerSource(queue:sendQueue)
        timer.schedule(deadline:.now()+0.5,repeating:0.5)
        timer.setEventHandler { [weak self] in
            guard let self,let sent=window.oldest,ProcessInfo.processInfo.systemUptime-sent>1 else{return}
            lane.abandonOutbound()
        }
        watchdog=timer;timer.resume()
    }
    private func clearVideoState() {
        captionAudio.setPeerDemand(false)
        lane.stop();watchdog?.cancel();watchdog=nil;requestedLAN=false;usingLAN=false;hasLANCapability=false
        videoPeer=nil;videoGeneration &+= 1;awaitingAck=false;window=VideoSendWindow();overlap=false
    }
    private var videoPeer: MCPeerID?
    private var videoGeneration: UInt64 = 0
    func videoTicket() -> UInt64? {
        sendQueue.sync { videoPeer != nil && !awaitingAck && window.empty ? videoGeneration : nil }
    }
    func disableVideo(_ ticket: UInt64) {
        sendQueue.sync { if ticket == videoGeneration { videoPeer = nil; videoGeneration &+= 1 } }
    }
    @discardableResult func sendVideo(_ packet: Data, ticket: UInt64) -> Bool {
        sendQueue.sync {
            let now=ProcessInfo.processInfo.systemUptime
            guard ticket == videoGeneration, !awaitingAck, let peer=videoPeer,
                  window.hasSlot(overlap:overlap) else { return false }
            do {
                if hasLANCapability && !requestedLAN {
                    requestedLAN=true
                    try? session.send(Data("SLLANREQ".utf8),toPeers:[peer],with:.reliable)
                }
                if !usingLAN, lane.available, window.empty {
                    usingLAN=true;startWatchdog()
                }
                let packet=captionAudio.pack(packet)
                if usingLAN {
                    guard lane.send(packet) else {lane.abandonOutbound();return false}
                } else {try session.send(packet,toPeers:[peer],with:.reliable)}
                window.record(at:now)
                return true
            } catch { videoPeer = nil; videoGeneration &+= 1; return false }
        }
    }
    var onQualityRequest:((Int)->Void)?
    func requestQuality(_ level:Int){guard (0...2).contains(level),!session.connectedPeers.isEmpty else{return};try? session.send(Data("SLQUALITY\(level)".utf8),toPeers:session.connectedPeers,with:.reliable)}
    var onFacingRequest: ((String)->Void)?
    func requestFacing(_ front:Bool){
        guard !session.connectedPeers.isEmpty else{return}
        try? session.send(Data((front ? "SLCAMFRONT1" : "SLCAMBACK1").utf8),toPeers:session.connectedPeers,with:.reliable)
    }
    var onCameraRequest: (() -> Void)?
    var requestCameraWhenConnected = false
    func requestCamera() {
        guard !session.connectedPeers.isEmpty else { return }
        do { try session.send(Data("SLCAMERA1".utf8), toPeers: session.connectedPeers, with: .reliable); status = "已请求共享，请在对方设备确认" }
        catch { status = error.localizedDescription }
    }
    var onDisconnect: (() -> Void)?
    private static let processID=UUID().uuidString
    private let peer:MCPeerID
    init(label:String="") {
        #if canImport(UIKit)
        let name=UIDevice.current.model+" · "+UIDevice.current.name
        #else
        let name="Mac · "+ProcessInfo.processInfo.hostName
        #endif
        var suffix = label.isEmpty ? "" : " · " + label
        while suffix.utf8.count > 60 { suffix.removeLast() }
        var prefix = name
        while prefix.utf8.count + suffix.utf8.count > 63 { prefix.removeLast() }
        let display = prefix + suffix
        peer=MCPeerID(displayName:display)
        super.init()
        captionAudio.demandChanged = { [weak self] _ in
            guard let self else { return }
            sendQueue.async {
                let peers=self.session.connectedPeers
                guard !peers.isEmpty else { return }
                let command=self.captionAudio.requested ? "SLCAPON1" : "SLCAPOFF"
                try? self.session.send(Data(command.utf8),toPeers:peers,with:.reliable)
            }
        }
    }
    private lazy var session = MCSession(peer: peer, securityIdentity: nil, encryptionPreference: .required)
    private var advertiser: MCNearbyServiceAdvertiser?
    private var browser: MCNearbyServiceBrowser?
    private var pending: ((Bool, MCSession?) -> Void)?
    private let sendQueue = DispatchQueue(label: "classroom.network.send",qos:.userInteractive)
    private var awaitingAck = false // compatibility JPEG
    private var window=VideoSendWindow()
    private var overlap=false
    private let sendGate = DispatchSemaphore(value: 1)
    func start() {
        guard browser == nil else { return }
        session.delegate = self
        let advertiser = MCNearbyServiceAdvertiser(peer: peer, discoveryInfo: ["app":"ScreenLens", "protocol":"1", "process":Self.processID], serviceType: "classroom-lens")
        let browser = MCNearbyServiceBrowser(peer: peer, serviceType: "classroom-lens")
        self.advertiser = advertiser; self.browser = browser
        advertiser.delegate = self; browser.delegate = self
        advertiser.startAdvertisingPeer(); browser.startBrowsingForPeers()
        status = "正在发现附近设备"
    }
    func stop() {
        advertiser?.stopAdvertisingPeer(); browser?.stopBrowsingForPeers()
        advertiser = nil; browser = nil; pending?(false, nil); pending = nil; invitation = nil
        sendQueue.sync {clearVideoState()}
        session.disconnect(); peers = []; connected = []; status = "已断开"; onDisconnect?()
    }
    func connect(_ peer: MCPeerID) {
        guard connected.isEmpty else { status = "请先断开当前设备"; return }
        browser?.invitePeer(peer, to: session, withContext: Data("ScreenLens-v1".utf8), timeout: 30)
        status = "等待对方确认"
    }
    func answer(_ accept: Bool) {
        pending?(accept, accept ? session : nil); pending = nil; invitation = nil
    }
    func isReadyForFrame() -> Bool {
        sendQueue.sync { !session.connectedPeers.isEmpty && !awaitingAck && window.empty }
    }
    func sendFrame(_ data: Data, generation: UInt64? = nil) {
        guard data.count < 12_000_000, sendGate.wait(timeout: .now()) == .success else { return }
        sendQueue.async {
            defer { self.sendGate.signal() }
            guard !self.session.connectedPeers.isEmpty else { return }
            guard !self.awaitingAck, self.window.empty, generation == nil || generation == self.videoGeneration else { return }
            self.awaitingAck = true
            do { try self.session.send(self.captionAudio.pack(Data("SLF1".utf8) + data), toPeers: self.session.connectedPeers, with: .reliable) }
            catch { self.awaitingAck = false; DispatchQueue.main.async { self.status = "发送失败：\(error.localizedDescription)" } }
        }
    }
    func browser(_ browser: MCNearbyServiceBrowser, foundPeer peerID: MCPeerID, withDiscoveryInfo info: [String : String]?) {
        guard info?["protocol"] == "1",info?["process"] != Self.processID else { return }
        DispatchQueue.main.async { if !self.peers.contains(peerID) { self.peers.append(peerID) } }
    }
    func browser(_ browser: MCNearbyServiceBrowser, lostPeer peerID: MCPeerID) { DispatchQueue.main.async { self.peers.removeAll { $0 == peerID } } }
    func browser(_ browser: MCNearbyServiceBrowser, didNotStartBrowsingForPeers error: Error) { DispatchQueue.main.async { self.status = error.localizedDescription } }
    func advertiser(_ advertiser: MCNearbyServiceAdvertiser, didNotStartAdvertisingPeer error: Error) { DispatchQueue.main.async { self.status = error.localizedDescription } }
    func advertiser(_ advertiser: MCNearbyServiceAdvertiser, didReceiveInvitationFromPeer peerID: MCPeerID, withContext context: Data?, invitationHandler: @escaping (Bool, MCSession?) -> Void) {
        guard context == Data("ScreenLens-v1".utf8) else { invitationHandler(false,nil); return }
        DispatchQueue.main.async {
            guard self.pending == nil, self.session.connectedPeers.isEmpty else { invitationHandler(false,nil); return }
            self.pending = invitationHandler; self.invitation = peerID.displayName
        }
    }
    func session(_ session: MCSession, peer peerID: MCPeerID, didChange state: MCSessionState) {
        if state == .connected && captionAudio.requested {try? session.send(Data("SLCAPON1".utf8),toPeers:[peerID],with:.reliable)}
        if state == .notConnected {
            sendQueue.sync { clearVideoState() }
        } else if state == .connected, onVideoFrame != nil {
            try? session.send(Data("SLH264OK".utf8), toPeers: [peerID], with: .reliable)
            try? session.send(Data("SLWINDOW2".utf8), toPeers: [peerID], with: .reliable)
            try? session.send(Data("SLLANOK1".utf8),toPeers:[peerID],with:.reliable)
        }
        DispatchQueue.main.async {
            self.connected = session.connectedPeers
            self.status = state == .connected ? "已连接 \(peerID.displayName)" : state == .connecting ? "连接中" : "连接已断开"
            if state == .connected && self.requestCameraWhenConnected { self.requestCamera() }
            if state == .notConnected { self.onDisconnect?() }
        }
    }
    func session(_ session: MCSession, didReceive packet: Data, fromPeer peerID: MCPeerID) {
        guard session.connectedPeers.contains(peerID) else { return }
        if packet == Data("SLCAPON1".utf8) || packet == Data("SLCAPOFF".utf8) {
            captionAudio.setPeerDemand(packet == Data("SLCAPON1".utf8))
            return
        }
        guard let data=captionAudio.unpack(packet) else {return}
        if packet.count != data.count && !(data.starts(with:"SLV1".utf8) || data.starts(with:"SLF1".utf8)) {return}
        if data == Data("SLH264OK".utf8) {
            sendQueue.sync { videoPeer = peerID; videoGeneration &+= 1; onFrameReady?() }
            return
        }
        if data == Data("SLLANOK1".utf8) {
            sendQueue.async { if self.videoPeer == peerID { self.hasLANCapability=true } }
            return
        }
        if data == Data("SLLANREQ".utf8) {
            sendQueue.async { if self.onVideoFrame != nil, self.session.connectedPeers.contains(peerID) {self.lane.offer()} }
            return
        }
        if data.count<512, data.starts(with:"SLOFFER1".utf8) {
            sendQueue.async {
                guard self.requestedLAN,self.videoPeer == peerID,
                      let offer=try? JSONDecoder().decode(NearbyVideoChannel.Offer.self,from:Data(data.dropFirst(8))) else{return}
                self.lane.connect(offer)
            }
            return
        }
        if data == Data("SLWINDOW2".utf8) {
            sendQueue.sync { if videoPeer == peerID { overlap=true } }
            return
        }
        if data == Data("SLVNO".utf8) {
            sendQueue.sync {
                window.acknowledge(at:ProcessInfo.processInfo.systemUptime)
                videoPeer=nil; videoGeneration &+= 1; overlap=false; onFrameReady?()
            }
            return
        }
        if data.starts(with: "SLV1".utf8) {
            let ok = data.count <= 12_000_000 && onVideoFrame?(data) == true
            try? session.send(Data((ok ? "SLA1" : "SLVNO").utf8), toPeers: [peerID], with: .reliable)
            return
        }
        if data.count == 10,let command=String(data:data,encoding:.utf8),command.hasPrefix("SLQUALITY"),let level=Int(command.dropFirst(9)),(0...2).contains(level){DispatchQueue.main.async{self.onQualityRequest?(level)};return}
        if data == Data("SLCAMFRONT1".utf8) || data == Data("SLCAMBACK1".utf8){DispatchQueue.main.async{self.onFacingRequest?(data==Data("SLCAMFRONT1".utf8) ? "front" : "back")};return}
        if data == Data("SLCAMERA1".utf8) { DispatchQueue.main.async { self.onCameraRequest?() }; return }
        if data == Data("SLA1".utf8) {
            sendQueue.async {
                if self.awaitingAck { self.awaitingAck=false }
                else { self.window.acknowledge(at:ProcessInfo.processInfo.systemUptime) }
                self.onFrameReady?()
            }
            return
        }
        guard data.count <= 12_000_004, data.starts(with: Data("SLF1".utf8)) else { return }
        onFrame?(Data(data.dropFirst(4)))
        try? session.send(Data("SLA1".utf8), toPeers: [peerID], with: .reliable)
    }
    func session(_ session: MCSession, didReceive stream: InputStream, withName streamName: String, fromPeer peerID: MCPeerID) {}
    func session(_ session: MCSession, didStartReceivingResourceWithName resourceName: String, fromPeer peerID: MCPeerID, with progress: Progress) {}
    func session(_ session: MCSession, didFinishReceivingResourceWithName resourceName: String, fromPeer peerID: MCPeerID, at localURL: URL?, withError error: Error?) {}
}
