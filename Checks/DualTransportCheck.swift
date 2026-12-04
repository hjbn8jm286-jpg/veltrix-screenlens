import Foundation
@main struct DualTransportCheck {
    @MainActor static func main() async throws {
        let first=AndroidReceiver(port:49888,label:"test1"),second=AndroidReceiver(port:49889,label:"test2")
        let client1=DirectCameraLink(),client2=DirectCameraLink()
        let lock=NSLock();var frames1:[Data]=[],frames2:[Data]=[]
        first.onFrame={data in lock.withLock{frames1.append(data)}}
        second.onFrame={data in lock.withLock{frames2.append(data)}}
        first.start();second.start()
        for _ in 0..<150 {if !first.port.isEmpty && !second.port.isEmpty{break};try await Task.sleep(for:.milliseconds(100))}
        precondition(first.port=="49888" && second.port=="49889")
        client1.connect(host:"127.0.0.1",port:first.port,pin:first.fingerprint,code:first.pairingCode)
        client2.connect(host:"127.0.0.1",port:second.port,pin:second.fingerprint,code:second.pairingCode)
        for _ in 0..<100 {if client1.connected && client2.connected{break};try await Task.sleep(for:.milliseconds(100))}
        precondition(client1.connected && client2.connected)
        client1.sendFrame(Data("first-source".utf8));client2.sendFrame(Data("second-source".utf8))
        for _ in 0..<100 {if lock.withLock({!frames1.isEmpty && !frames2.isEmpty}){break};try await Task.sleep(for:.milliseconds(50))}
        precondition(lock.withLock{frames1==[Data("first-source".utf8)] && frames2==[Data("second-source".utf8)]})
        client1.disconnect();try await Task.sleep(for:.milliseconds(200))
        client2.sendFrame(Data("second-still-running".utf8))
        for _ in 0..<100 {if lock.withLock({frames2.count==2}){break};try await Task.sleep(for:.milliseconds(50))}
        precondition(lock.withLock{frames2.last==Data("second-still-running".utf8)})
        client2.disconnect();first.stop();second.stop()
        print("PASS: simultaneous encrypted sources stay isolated; stopping one preserves the other")
    }
}
