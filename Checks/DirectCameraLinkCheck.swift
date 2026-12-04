import Foundation
@main struct DirectLinkCheck {
    @MainActor static func main() async throws {
        let receiver=AndroidReceiver();let client=DirectCameraLink()
        let lock=NSLock();var received=false
        var acceptedVideo = false
        receiver.onVideoFrame = { data in
            let accepted = data == Data("SLV1-test".utf8)
            if accepted { lock.withLock { acceptedVideo = true } }
            return accepted
        }
        receiver.onFrame={data in lock.withLock{received=data==Data("direct-frame".utf8)}}
        receiver.start()
        for _ in 0..<150 where receiver.port.isEmpty {try await Task.sleep(for:.milliseconds(100))}
        precondition(!receiver.port.isEmpty,receiver.status)
        let wrongPin=receiver.fingerprint.hasPrefix("0") ? "1111111111111111" : "0000000000000000"
        client.connect(host:"127.0.0.1",port:receiver.port,pin:wrongPin,code:receiver.pairingCode)
        try await Task.sleep(for:.seconds(1));precondition(!client.connected)
        client.connect(host:"127.0.0.1",port:receiver.port,pin:receiver.fingerprint,code:receiver.pairingCode)
        for _ in 0..<100 where !client.connected {try await Task.sleep(for:.milliseconds(100))}
        precondition(client.connected,client.status)
        guard let ticket = client.videoTicket() else { fatalError("missing negotiated video capability") }
        client.sendFrame(Data("SLV1-test".utf8), videoTicket: ticket)
        for _ in 0..<100 {
            if lock.withLock({ acceptedVideo }) && client.isReadyForFrame() { break }
            try await Task.sleep(for: .milliseconds(20))
        }
        precondition(lock.withLock { acceptedVideo })
        client.sendFrame(Data("SLV1-unsupported".utf8), videoTicket: ticket)
        for _ in 0..<100 {
            if client.isReadyForFrame() && client.videoTicket() == nil { break }
            try await Task.sleep(for: .milliseconds(20))
        }
        precondition(client.connected && client.videoTicket() == nil)
        client.sendFrame(Data("direct-frame".utf8))
        for _ in 0..<100 {if lock.withLock({received}){break};try await Task.sleep(for:.milliseconds(50))}
        precondition(lock.withLock{received})
        let originalCode=receiver.pairingCode
        client.disconnect();receiver.stop()
        for _ in 0..<100 where !receiver.port.isEmpty {try await Task.sleep(for:.milliseconds(50))}
        receiver.start()
        for _ in 0..<100 where receiver.port.isEmpty {try await Task.sleep(for:.milliseconds(50))}
        precondition(receiver.port=="49778")
        precondition(receiver.pairingCode==originalCode)
        receiver.stop()
        print("PASS: actual direct client rejects wrong certificate pin and negotiates video, handles decoder rejection, and transmits legacy frames; stable port and pairing survive restart")
    }
}
