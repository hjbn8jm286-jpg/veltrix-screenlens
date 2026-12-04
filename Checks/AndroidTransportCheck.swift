import Foundation

@main struct AndroidTransportCheck {
    @MainActor static func main() async throws {
        let receiver = AndroidReceiver()
        let lock = NSLock(); var frames = 0
        receiver.onFrame = { data in if data == Data("synthetic-frame".utf8) { lock.lock(); frames += 1; lock.unlock() } }
        receiver.start()
        for _ in 0..<150 where receiver.port.isEmpty { try await Task.sleep(for:.milliseconds(100)) }
        guard let port = Int(receiver.port), port > 0 else { throw NoteError(text:"TLS listener failed: "+receiver.status) }
        let script = """
        import sys,json,ssl,socket,struct,hashlib
        cfg=json.load(sys.stdin)
        def connect():
          raw=socket.create_connection(('127.0.0.1',cfg['port']),timeout=5)
          ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT);ctx.check_hostname=False;ctx.verify_mode=ssl.CERT_NONE
          s=ctx.wrap_socket(raw,server_hostname='screenlens.local')
          assert hashlib.sha256(s.getpeercert(binary_form=True)).hexdigest().upper().startswith(cfg['pin'])
          return s
        def send(s,b):s.sendall(struct.pack('>I',len(b))+b)
        with connect() as s:
          send(s,json.dumps({'token':'invalid','name':'test'}).encode())
          assert s.recv(1)==b''
        with connect() as s:
          send(s,json.dumps({'token':cfg['token'],'name':'Synthetic Android'}).encode());assert s.recv(1)==bytes([1])
          send(s,b'synthetic-frame');assert s.recv(1)==bytes([1])
          s.sendall(struct.pack('>I',12000001));assert s.recv(1)==b''
        print('PASS: TLS pin check, invalid token rejection, paired frame ACK, oversized packet rejection')
        """
        let process = Process(); process.executableURL=URL(fileURLWithPath:"/usr/bin/python3");process.arguments=["-c",script]
        let input=Pipe();process.standardInput=input
        try process.run()
        let data=try JSONSerialization.data(withJSONObject:["port":port,"pin":receiver.fingerprint,"token":receiver.pairingCode])
        input.fileHandleForWriting.write(data);try input.fileHandleForWriting.close()
        while process.isRunning { try await Task.sleep(for:.milliseconds(50)) }
        guard process.terminationStatus==0 else { throw NoteError(text:"TLS client checks failed") }
        lock.lock();let count=frames;lock.unlock();precondition(count==1)
        receiver.stop()
    }
}
